import hashlib
import pytest
import sqlglot
from report_agent.execution.report_query_scope import prepare_report_query,validate_generation_query,REPORT_SCOPE_MODE
from report_agent.execution.safety import UnsafeQueryError

REFS=('schema:u9:table:Receivable','schema:u9:column:Receivable.id','schema:u9:column:Receivable.amount')


def test_unbounded_report_kept_byte_exact_bounded_probe_is_separate():
    sql='SELECT r.id AS id, r.amount AS amount FROM dbo.Receivable AS r ORDER BY r.id;'
    p=prepare_report_query(sql,REFS,20)
    assert p['authored_sql']==sql
    assert p['authored_sql_sha256']==hashlib.sha256(sql.encode()).hexdigest()
    assert 'TOP 20' in p['probe_sql']
    assert p['probe_presentation_order_removed'] is True
    assert p['authored_scope_modified'] is False and p['probe_executed'] is False
    assert p['business_result_complete'] is False


def test_authored_business_top_and_nested_joins_order_unchanged():
    sql='SELECT TOP (10000) r.id AS id FROM dbo.Receivable AS r WHERE r.amount>0 ORDER BY r.id DESC'
    p=prepare_report_query(sql,REFS,20)
    tree=sqlglot.parse_one(p['probe_sql'],read='tsql')
    assert p['authored_sql']==sql
    inner=tree.find(sqlglot.exp.Subquery).this
    assert int(inner.args['limit'].expression.this)==10000
    assert inner.args['order'] is not None
    assert p['probe_presentation_order_removed'] is False


def test_cte_output_gate_keeps_physical_lineage():
    sql='WITH c AS (SELECT r.id AS id FROM dbo.Receivable r) SELECT c.id AS id FROM c'
    p=prepare_report_query(sql,REFS,10)
    assert p['lineage'].physical_tables==('receivable',)
    assert p['authored_sql']==sql


@pytest.mark.parametrize('sql',[
    'SELECT r.unknown AS id FROM dbo.Receivable r',
    'SELECT x.id AS id FROM dbo.Unknown x',
    'SELECT r.id AS id FROM other.Receivable r',
    'SELECT r.id AS id FROM OtherDb.dbo.Receivable r',
    'SELECT r.id AS id INTO newtable FROM dbo.Receivable r',
    'SELECT r.* FROM dbo.Receivable r',
    'SELECT r.id AS id,r.amount AS ID FROM dbo.Receivable r',
    'SELECT r.id AS id FROM dbo.Receivable r; DELETE FROM dbo.Receivable',
    'SELECT dbo.UnknownFunction(r.id) AS id FROM dbo.Receivable r'])
def test_wrapper_does_not_authorize_unsafe_or_unknown_sources(sql):
    with pytest.raises((UnsafeQueryError,ValueError)):
        prepare_report_query(sql,REFS,20)


def test_default_existing_gate_still_requires_authored_top():
    sql='SELECT id AS id FROM dbo.Receivable'
    with pytest.raises(UnsafeQueryError):validate_generation_query(sql,20,'tsql',REFS)
    assert validate_generation_query(sql,20,'tsql',REFS,query_scope_mode=REPORT_SCOPE_MODE)['authored_sql']==sql


def test_non_tsql_limit_cannot_be_transpiled_into_an_accepted_report():
    with pytest.raises(UnsafeQueryError,match='native T-SQL'):
        prepare_report_query('SELECT id AS id FROM dbo.Receivable LIMIT 20',REFS,10)
