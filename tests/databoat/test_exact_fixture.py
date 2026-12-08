"""Exact synthetic execution, separate from SQL Server/enterprise acceptance."""
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
import importlib
from pathlib import Path
import sqlite3

import pytest

from core.experiments.semantic_cases import load_case, write_fixture_database


def test_independent_exact_fixture_executor_is_present():
    assert (Path(__file__).resolve().parents[2] / 'core/experiments/exact_fixture.py').is_file(), \
        'Independent exact synthetic fixture executor is missing'


@pytest.fixture
def exact():
    pytest.importorskip('duckdb', reason='Install the experiments extra for exact execution tests')
    return importlib.import_module('core.experiments.exact_fixture')


def test_decimal_cast_multiplication_preserves_beyond_binary_float_precision(exact, tmp_path):
    case = load_case('amount_units')
    case['sqlite_data']['tables'][0]['rows'] = [
        ['00001', 'DEMO', 9007199254740993, 'large'],
        ['00002', 'DEMO', -9007199254740993, None],
        ['00003', 'DEMO', None, 'unknown'],
    ]
    path = write_fixture_database(case, tmp_path / 'source.sqlite')
    before = path.read_bytes()
    fetch = exact.make_exact_fixture_fetcher(path, case)
    rows = fetch('SELECT TOP (4) v.Id AS code, CAST(v.A1 AS DECIMAL(28,0)) * 10000 AS amount '
                 'FROM synthetic.dbo.Vouchers AS v ORDER BY v.Id', 4)
    assert rows == [
        {'code': '00001', 'amount': Decimal('90071992547409930000')},
        {'code': '00002', 'amount': Decimal('-90071992547409930000')},
        {'code': '00003', 'amount': None},
    ]
    assert type(rows[0]['amount']) is Decimal
    assert path.read_bytes() == before


def _formal(case, path, fetcher, plan=None):
    from core.execution import prepare_query, execute_query
    from core.experiments.semantic_cases import prepare_case_candidate
    from report_agent.requirements.generation import compile_query_contract
    inputs = case['generator_input']
    proposal = compile_query_contract(inputs['requirement'], prepare_case_candidate(case),
                                     inputs['registry'], plan or case['evaluator_only']['correct_plan'])
    checked = prepare_query(proposal['sql_proposal'], inputs['parameters'],
                            proposal['query_contract'], max_rows=50)
    return execute_query(checked, fetcher(path, case))


def test_actual_decimal_plan_succeeds_without_relaxing_production_float_gate(exact, tmp_path):
    from core.experiments.semantic_suite import _fetcher
    case = load_case('amount_units')
    plan = deepcopy(case['evaluator_only']['correct_plan'])
    plan['projections'][1].update(expression='CAST(o.A1 AS decimal(28,0)) * 10000', type='decimal')
    path = write_fixture_database(case, tmp_path / 'source.sqlite')
    with pytest.raises(ValueError, match='Lossy float'):
        _formal(case, path, lambda p, c: _fetcher(p), plan)
    snapshot = _formal(case, path, exact.make_exact_fixture_fetcher, plan)
    assert snapshot['complete'] and not snapshot['truncated']
    assert snapshot['rows'][0][1] == '20000'
    assert snapshot['rows'][1][1] == '-10000'
    assert snapshot['rows'][2][1] is None


def test_native_datetime_null_and_text_codes_survive(exact, tmp_path):
    case = load_case('time_basis')
    case['sqlite_data']['tables'][0]['rows'][0][0] = '00042'
    path = write_fixture_database(case, tmp_path / 'source.sqlite')
    metadata = deepcopy(case['sqlite_data'])
    for table in metadata['tables']:
        table.pop('rows')
    fetch = exact.make_exact_fixture_fetcher(path, metadata)
    rows = fetch('SELECT TOP (8) s.Id AS code, s.D1 AS event_date, s.Qty AS qty '
                 'FROM dbo.Shipments AS s ORDER BY s.Id', 8)
    assert rows[0] == {'code': '00042', 'event_date': datetime(2026, 11, 2, 10, 15, 30), 'qty': 5}
    assert rows[2]['event_date'] is None


@pytest.mark.parametrize('case_id', ('time_basis', 'amount_units', 'join_cardinality', 'organization_scope'))
def test_existing_positive_plans_retain_formal_typed_gold(exact, tmp_path, case_id):
    case = load_case(case_id)
    path = write_fixture_database(case, tmp_path / 'source.sqlite')
    before = path.read_bytes()
    snapshot = _formal(case, path, exact.make_exact_fixture_fetcher)
    assert sorted(snapshot['rows']) == sorted(case['evaluator_only']['reference_rows'])
    assert snapshot['complete'] and not snapshot['truncated']
    assert path.read_bytes() == before


@pytest.mark.parametrize('case_id,mutation', [
    ('time_basis', 'wrong_datetime'),
    ('amount_units', 'missing_conversion'),
    ('join_cardinality', 'duplicated_parent_amount'),
    ('join_cardinality', 'lost_parent'),
    ('join_cardinality', 'distinct_child_quantity'),
    ('organization_scope', 'wrong_organization_role'),
])
def test_wrong_semantic_plans_remain_wrong_under_exact_execution(exact, tmp_path, case_id, mutation):
    from core.experiments.semantic_suite import score_result
    case = load_case(case_id)
    plan = deepcopy(case['evaluator_only']['correct_plan'])
    if mutation == 'wrong_datetime':
        plan['projections'][1]['expression'] = 'o.D2'
    elif mutation == 'missing_conversion':
        plan['projections'][1]['expression'] = 'o.A1'
    elif mutation == 'duplicated_parent_amount':
        plan['projections'][1]['expression'] = 'SUM(o.StoredTotal)'
    elif mutation == 'lost_parent':
        plan['joins'][0]['kind'] = 'INNER'
    elif mutation == 'distinct_child_quantity':
        plan['projections'][2]['expression'] = 'SUM(DISTINCT l.Qty)'
    else:
        plan['predicates'] = ['o.SiteOrg = @org']
    path = write_fixture_database(case, tmp_path / 'source.sqlite')
    snapshot = _formal(case, path, exact.make_exact_fixture_fetcher, plan)
    score = score_result(case, snapshot=snapshot, pending=[], state='executed')
    assert score['measurement_available']
    assert score['primary_value_accuracy'] < 100
    assert not score['whole_row_equal']


@pytest.mark.parametrize('sql', [
    'DELETE FROM dbo.Vouchers',
    'SELECT TOP (1) v.Id FROM dbo.Vouchers v; SELECT 1',
    'SELECT TOP (1) v.Id INTO Stolen FROM dbo.Vouchers v',
    "SELECT TOP (1) value FROM read_csv('https://example.invalid/data.csv')",
    "SELECT TOP (1) read_blob('private.key') AS value FROM dbo.Vouchers v",
    "SELECT TOP (1) getenv('HOME') AS value FROM dbo.Vouchers v",
    "SELECT TOP (1) query('ATTACH secret') AS value FROM dbo.Vouchers v",
    "SELECT TOP (1) v.Id FROM OtherDB.dbo.Vouchers v",
    "SELECT TOP (1) v.Id FROM synthetic.private.Vouchers v",
    'INSTALL httpfs',
    'LOAD httpfs',
    "COPY (SELECT 1) TO 'leak.csv'",
    'ATTACH database.sqlite AS other',
    'SELECT v.Id FROM dbo.Vouchers v',
    'SELECT TOP (1) v.Missing FROM dbo.Vouchers v',
])
def test_rejects_unsafe_or_unregistered_sql_before_execution(exact, tmp_path, sql):
    case = load_case('amount_units')
    path = write_fixture_database(case, tmp_path / 'source.sqlite')
    before = path.read_bytes()
    fetch = exact.make_exact_fixture_fetcher(path, case)
    with pytest.raises(ValueError):
        fetch(sql, 10)
    assert path.read_bytes() == before
    assert not (tmp_path / 'leak.csv').exists()


@pytest.mark.parametrize('expression', [
    'CAST(v.A1 AS DECIMAL(28,0)) / 3',
    'CAST(CAST(v.A1 AS DECIMAL(28,0)) / 3 AS DECIMAL(28,4))',
    'AVG(v.A1)',
    'CAST(v.A1 AS FLOAT)',
    'CAST(CAST(v.A1 AS FLOAT) AS DECIMAL(28,0))',
    'CAST(0.123456789012345678901234567890123456789012 AS DECIMAL(38,20))',
    'CAST(999999999999999999999999999999999999999999999999 AS VARCHAR(100))',
])
def test_float_arithmetic_cannot_be_hidden_by_final_decimal_cast(exact, tmp_path, expression):
    case = load_case('amount_units')
    path = write_fixture_database(case, tmp_path / 'source.sqlite')
    fetch = exact.make_exact_fixture_fetcher(path, case)
    with pytest.raises(ValueError, match='exact|float|division|supported'):
        fetch('SELECT TOP (1) ' + expression + ' AS amount FROM dbo.Vouchers v', 1)


@pytest.mark.parametrize('expression', [
    'CAST(v.Id AS VARCHAR(2))',
    'CAST(v.Id AS NVARCHAR(2))',
    'CAST(v.Id AS VARCHAR)',
    'CAST(1.5 AS DECIMAL)',
    'CAST(1.5 AS DECIMAL(28))',
    'CAST(CAST(v.A1 AS DECIMAL(28,1)) * 0.5 AS INT)',
    'CAST(CAST(v.A1 AS FLOAT4) AS DECIMAL(28,0))',
    'CAST(CAST(v.A1 AS DOUBLE PRECISION) AS DECIMAL(28,0))',
])
def test_casts_with_unverified_tsql_semantics_are_rejected(exact, tmp_path, expression):
    case = load_case('amount_units')
    path = write_fixture_database(case, tmp_path / 'source.sqlite')
    fetch = exact.make_exact_fixture_fetcher(path, case)
    with pytest.raises(ValueError, match='exact|precision|supported'):
        fetch('SELECT TOP (1) ' + expression + ' AS value FROM dbo.Vouchers v', 1)


@pytest.mark.parametrize('limit', (0, -1, True, 1.5, 5002))
def test_result_fetch_budget_is_finite(exact, tmp_path, limit):
    case = load_case('amount_units')
    path = write_fixture_database(case, tmp_path / 'source.sqlite')
    with pytest.raises(ValueError, match='budget|limit'):
        exact.make_exact_fixture_fetcher(path, case)('SELECT TOP (1) v.Id FROM dbo.Vouchers v', limit)


def test_missing_source_is_not_created(exact, tmp_path):
    path = tmp_path / 'missing.sqlite'
    with pytest.raises((FileNotFoundError, ValueError)):
        exact.make_exact_fixture_fetcher(path, load_case('amount_units'))
    assert not path.exists()


@pytest.mark.parametrize('envelope', ({}, {'tables': []}, {'origin': 'enterprise', 'tables': []}, []))
def test_synthetic_marker_is_required(exact, tmp_path, envelope):
    case = load_case('amount_units')
    path = write_fixture_database(case, tmp_path / 'source.sqlite')
    with pytest.raises(ValueError, match='synthetic|Synthetic'):
        exact.make_exact_fixture_fetcher(path, envelope)


def test_source_row_budget_is_global_across_tables(exact, tmp_path):
    case = load_case('join_cardinality')
    for table in case['sqlite_data']['tables']:
        table['rows'] = table['rows'] * 63  # 1008 across two individually bounded tables.
    path = write_fixture_database(case, tmp_path / 'source.sqlite')
    fetch = exact.make_exact_fixture_fetcher(path, case)
    with pytest.raises(ValueError, match='1000|budget'):
        fetch('SELECT TOP (1) o.Id FROM dbo.Orders o', 1)


def test_source_float_is_rejected_instead_of_stringified(exact, tmp_path):
    case = load_case('amount_units')
    case['sqlite_data']['tables'][0]['rows'][0][2] = 1.5
    path = write_fixture_database(case, tmp_path / 'source.sqlite')
    fetch = exact.make_exact_fixture_fetcher(path, case)
    with pytest.raises(ValueError, match='float|integer|source type'):
        fetch('SELECT TOP (1) v.Id FROM dbo.Vouchers v', 1)


def test_source_changes_after_binding_are_rejected(exact, tmp_path):
    case = load_case('amount_units')
    path = write_fixture_database(case, tmp_path / 'source.sqlite')
    fetch = exact.make_exact_fixture_fetcher(path, case)
    with sqlite3.connect(path) as db:
        db.execute('UPDATE Vouchers SET A1=100 WHERE Id=\'M01\'')
    with pytest.raises(ValueError, match='changed|fingerprint'):
        fetch('SELECT TOP (1) v.Id FROM dbo.Vouchers v', 1)


@pytest.mark.parametrize('mutation', ['view', 'extra_table', 'schema'])
def test_source_must_match_declared_ordinary_synthetic_schema(exact, tmp_path, mutation):
    case = load_case('amount_units')
    path = write_fixture_database(case, tmp_path / 'source.sqlite')
    with sqlite3.connect(path) as db:
        if mutation == 'view':
            db.execute('ALTER TABLE Vouchers RENAME TO Original')
            db.execute('CREATE VIEW Vouchers AS SELECT * FROM Original')
        elif mutation == 'extra_table':
            db.execute('CREATE TABLE PrivateExtra (Secret TEXT)')
        else:
            db.execute('ALTER TABLE Vouchers ADD COLUMN Extra TEXT')
    fetch = exact.make_exact_fixture_fetcher(path, case)
    with pytest.raises(ValueError, match='schema|table|ordinary'):
        fetch('SELECT TOP (1) v.Id FROM dbo.Vouchers v', 1)
