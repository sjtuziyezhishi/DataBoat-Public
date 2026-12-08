"""Pure synthetic semantic fixtures: formal planner/executor, no model calls."""
from copy import deepcopy
import importlib
import json
from pathlib import Path
import sqlite3

import pytest
import sqlglot
from sqlglot import exp


CASE_IDS = ('time_basis', 'amount_units', 'join_cardinality',
            'organization_scope', 'historical_negative')


@pytest.fixture
def cases_module():
    source = Path(__file__).resolve().parents[2]/'core/experiments/semantic_cases.py'
    assert source.is_file(), 'Pure synthetic semantic experiment fixtures are not implemented'
    return importlib.import_module('core.experiments.semantic_cases')


def test_five_independent_synthetic_domains_and_detached_copies(cases_module):
    assert cases_module.list_case_ids() == CASE_IDS
    cases = [cases_module.load_case(name) for name in CASE_IDS]
    assert len({case['family_id'] for case in cases}) == 5
    for case in cases:
        assert case['synthetic'] is True
        assert case['origin'] == 'SYSTEM_TEST_SYNTHETIC'
        assert case['generator_input']['parameters']['org'] == 'DEMO'
        assert set(case['generator_input']['scope_bindings'].values()) == set(case['generator_input']['requirement']['scope'])
        case['generator_input']['requirement']['title'] = 'modified caller copy'
        assert cases_module.load_case(case['case_id'])['generator_input']['requirement']['title'] != 'modified caller copy'
    with pytest.raises(ValueError, match='Unknown'):
        cases_module.load_case('enterprise')


@pytest.mark.parametrize('case_id', CASE_IDS)
def test_complete_index_and_model_candidate_do_not_include_evaluator_or_rows(cases_module, case_id):
    case = cases_module.load_case(case_id)
    index = cases_module.build_evidence_index(case)
    candidate = cases_module.prepare_case_candidate(case)
    generator = case['generator_input']
    expected_tables = ['dbo.'+table['name'] for table in case['sqlite_data']['tables']]
    assert index.config['selected_catalog_tables'] == expected_tables
    assert len(expected_tables) <= 20 and len(index.records) <= 5000
    assert set(candidate['schema_refs']) == {record.ref_id for record in index.records}
    assert len(generator['requirement']['fields']) >= 3
    assert all(len(table['rows']) >= 6 for table in case['sqlite_data']['tables'])
    # Both model metadata builders must be independent of the evaluator and data rows.
    case['evaluator_only'] = {'reference_rows': [['GOLD_SENTINEL']], 'correct_plan': 'GOLD_SENTINEL'}
    for table in case['sqlite_data']['tables']:
        table['rows'] = [['ROW_SENTINEL']]
    assert cases_module.build_evidence_index(case).index_hash == index.index_hash
    assert cases_module.prepare_case_candidate(case) == candidate
    encoded = json.dumps({'generator': generator, 'candidate': candidate}, ensure_ascii=False)
    assert 'GOLD_SENTINEL' not in encoded and 'ROW_SENTINEL' not in encoded
    for forbidden in ('reference_rows', 'correct_plan', 'evaluator_only'):
        assert forbidden not in encoded
    assert generator['prior_feedback']['report_id'] != generator['requirement']['report_id']
    assert generator['prior_feedback']['origin'] == 'SYSTEM_TEST_SYNTHETIC'


@pytest.mark.parametrize('case_id', CASE_IDS)
def test_synthetic_feedback_proposals_match_exact_context_and_only_approved_arm_is_used(cases_module, tmp_path, case_id):
    from core.semantics import SemanticRepository
    from report_agent.knowledge.integration import attach_confirmed_knowledge
    case = cases_module.load_case(case_id)
    inputs = case['generator_input']
    context = inputs['knowledge_context']
    assert context['on_date'] == '2026-11-24'
    assert context['organization'] == 'DEMO'
    required_fields = {'field:'+field['id'] for field in inputs['requirement']['fields']}
    assert set(context['scope']) <= required_fields
    candidate = cases_module.prepare_case_candidate(case)
    for arm in ('without', 'with'):
        repository = SemanticRepository(tmp_path/(arm+'.sqlite'))
        for proposal in inputs['knowledge_proposals']:
            assert proposal['status'] == 'proposed'
            assert proposal['source_id'] == context['source_id']
            assert proposal['organization'] == context['organization']
            assert proposal['schema_sha256'] == context['schema_sha256']
            assert proposal['term'] in context['terms']
            assert proposal['content']['origin'] == 'SYSTEM_TEST_SYNTHETIC'
            assert inputs['prior_feedback']['id'] in proposal['raw_feedback_refs']
            saved = repository.propose(proposal)
            if arm == 'with':
                repository.approve(saved['entry_id'], reviewer='SYSTEM_TEST_SYNTHETIC',
                                   role='it', proposal_sha256=saved['sha256'])
        attached = attach_confirmed_knowledge(candidate, inputs['requirement'], inputs['registry'],
            repository.store, context['on_date'], retrieval_context=context)
        assert len(attached['knowledge_entries']) == (len(inputs['knowledge_proposals']) if arm == 'with' else 0)
        assert attached['knowledge_conflicts'] == []


def _execute_fixture(cases_module, case, path, plan=None):
    from core.execution import prepare_query, execute_query
    from report_agent.requirements.generation import compile_query_contract
    inputs = case['generator_input']
    proposal = compile_query_contract(inputs['requirement'], cases_module.prepare_case_candidate(case),
        inputs['registry'], plan or case['evaluator_only']['correct_plan'])
    checked = prepare_query(proposal['sql_proposal'], inputs['parameters'],
                            proposal['query_contract'], max_rows=50)
    def fetch(sql, limit):
        tree = sqlglot.parse_one(sql, read='tsql')
        for table in tree.find_all(exp.Table):
            table.set('catalog', None)
            table.set('db', None)
        with sqlite3.connect(path.as_uri()+'?mode=ro', uri=True) as db:
            db.execute('PRAGMA query_only=ON')
            cursor = db.execute(tree.sql(dialect='sqlite'))
            names = [item[0] for item in cursor.description]
            return [dict(zip(names, row)) for row in cursor.fetchmany(limit)]
    return execute_query(checked, fetch)


@pytest.mark.parametrize('case_id', CASE_IDS[:-1])
def test_evaluator_plan_executes_through_formal_gate_and_matches_complete_typed_gold(cases_module, tmp_path, case_id):
    case = cases_module.load_case(case_id)
    database = cases_module.write_fixture_database(case, tmp_path/'source.sqlite')
    before = database.read_bytes()
    snapshot = _execute_fixture(cases_module, case, database)
    gold = case['evaluator_only']
    assert gold['expected_pending'] is False
    assert len(gold['reference_rows']) >= 6
    assert snapshot['columns'] == gold['columns']
    assert sorted(snapshot['rows']) == sorted(gold['reference_rows'])
    assert snapshot['complete'] is True and snapshot['truncated'] is False
    assert database.read_bytes() == before
    assert any(value is None for row in gold['reference_rows'] for value in row)
    assert any(type(value) is int and value < 0 for row in gold['reference_rows'] for value in row)
    with pytest.raises(FileExistsError):
        cases_module.write_fixture_database(case, database)
    assert database.read_bytes() == before


@pytest.mark.parametrize('case_id,field_id,wrong_expression', [
    ('time_basis', 'event_date', 'o.D2'),
    ('amount_units', 'amount_yuan', 'o.A1'),
    ('join_cardinality', 'amount', 'SUM(o.StoredTotal)'),
])
def test_fixture_distinguishes_targeted_semantic_errors(cases_module, tmp_path, case_id, field_id, wrong_expression):
    case = cases_module.load_case(case_id)
    database = cases_module.write_fixture_database(case, tmp_path/'source.sqlite')
    wrong = deepcopy(case['evaluator_only']['correct_plan'])
    next(row for row in wrong['projections'] if row['field_id'] == field_id)['expression'] = wrong_expression
    snapshot = _execute_fixture(cases_module, case, database, wrong)
    assert sorted(snapshot['rows']) != sorted(case['evaluator_only']['reference_rows'])


def test_organization_fixture_exposes_wrong_role_filter(cases_module, tmp_path):
    case = cases_module.load_case('organization_scope')
    database = cases_module.write_fixture_database(case, tmp_path/'source.sqlite')
    wrong = deepcopy(case['evaluator_only']['correct_plan'])
    wrong['predicates'] = ['o.SiteOrg = @org']
    snapshot = _execute_fixture(cases_module, case, database, wrong)
    assert sorted(snapshot['rows']) != sorted(case['evaluator_only']['reference_rows'])


@pytest.mark.parametrize('mistake', ['inner_join', 'distinct_quantity'])
def test_join_fixture_detects_lost_parents_and_deduplicated_children(cases_module, tmp_path, mistake):
    case = cases_module.load_case('join_cardinality')
    database = cases_module.write_fixture_database(case, tmp_path/'source.sqlite')
    wrong = deepcopy(case['evaluator_only']['correct_plan'])
    if mistake == 'inner_join':
        wrong['joins'][0]['kind'] = 'INNER'
    else:
        next(row for row in wrong['projections'] if row['field_id'] == 'quantity')['expression'] = 'SUM(DISTINCT l.Qty)'
    snapshot = _execute_fixture(cases_module, case, database, wrong)
    assert sorted(snapshot['rows']) != sorted(case['evaluator_only']['reference_rows'])


def test_historical_case_has_no_manufactured_balance_reference(cases_module):
    case = cases_module.load_case('historical_negative')
    assert case['evaluator_only']['expected_pending'] is True
    assert case['evaluator_only']['reference_rows'] is None
    assert case['evaluator_only']['correct_plan'] is None
    assert case['generator_input']['parameters']['as_of'] == '2026-06-30'
    assert [resource['table'] for resource in case['generator_input']['registry']['resources']] == ['CurrentBalance']
    assert case['generator_input']['knowledge_proposals'][0]['kind'] == 'negative_fact'


def test_time_requirement_explicitly_preserves_non_midnight_business_time(cases_module):
    case = cases_module.load_case('time_basis')
    inputs = case['generator_input']
    field = next(field for field in inputs['requirement']['fields'] if field['id'] == 'event_date')
    assert field['label'] == field['meaning'] == '发运业务时间（保留时分秒）'
    assert inputs['knowledge_proposals'][0]['term'] == field['meaning']
    assert field['meaning'] in inputs['knowledge_context']['terms']
    timestamps = [row[1] for row in case['evaluator_only']['reference_rows'] if row[1] is not None]
    assert sum(not value.endswith('T00:00:00') for value in timestamps) >= 2
    assert 'hour/minute/second' in inputs['prior_feedback']['instruction']


def test_failed_fixture_write_closes_and_removes_only_its_new_file(cases_module, tmp_path):
    case = cases_module.load_case('amount_units')
    case['sqlite_data']['tables'][0]['rows'][0][0] = {'unsupported': 'SQLite binding'}
    target = tmp_path/'failed.sqlite'
    with pytest.raises((sqlite3.InterfaceError, sqlite3.ProgrammingError)):
        cases_module.write_fixture_database(case, target)
    assert not target.exists()
