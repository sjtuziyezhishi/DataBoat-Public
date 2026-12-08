import pytest
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog, validate_registered_read_only_sql
from report_agent.execution.shared_validation import validate_evidenced_read_only_sql
from report_agent.execution.safety import UnsafeQueryError, validate_read_only_sql

REFS = tuple(ref for table in ('left_items', 'right_items') for ref in (
    f'schema:u9:table:dbo.{table}', f'schema:u9:column:dbo.{table}.id'))

def catalog():
    return RegisteredNamespaceCatalog([
        dict(database='warehouse', schema='dbo', table=table,
             columns=[dict(name='id', type='int')], source_sha256='a'*64,
             provenance='synthetic-test') for table in ('left_items','right_items')])

def registered(sql):
    return validate_registered_read_only_sql(sql, 10, catalog(), default_database='warehouse')

@pytest.mark.parametrize('operator', ['UNION', 'UNION ALL', 'INTERSECT', 'EXCEPT'])
@pytest.mark.parametrize('cte', [True, False])
def test_all_branches_have_physical_lineage(operator, cte):
    body = f'SELECT id FROM dbo.left_items {operator} SELECT id FROM dbo.right_items'
    sql = (f'WITH c AS ({body}) SELECT TOP (3) id FROM c' if cte else
           f'SELECT TOP (3) id FROM ({body}) c')
    result = registered(sql)
    assert result.original_sql == sql
    assert {r[2] for r in result.resource_names} == {'left_items','right_items'}
    assert len(result.lineage.physical_tables) == 2
    assert len(result.lineage.physical_leaves) == 2
    shared = validate_evidenced_read_only_sql(sql, 10, 'tsql', REFS)
    assert set(shared.physical_tables) == {'left_items','right_items'}
    assert {(leaf.table, leaf.column) for leaf in shared.physical_leaves} == {
        ('left_items','id'), ('right_items','id')}

@pytest.mark.parametrize('branch', [
    'SELECT id FROM dbo.unknown_items',
    'SELECT secret FROM dbo.right_items',
    'SELECT evil(id) FROM dbo.right_items',
    'SELECT dbo.evil(id) FROM dbo.right_items',
    'SELECT id INTO stolen FROM dbo.right_items',
    'DELETE FROM dbo.right_items',
    'UPDATE dbo.right_items SET id=1',
    'EXEC evil',
    'SELECT id FROM dbo.right_items; DROP TABLE dbo.left_items',
])
def test_unsafe_branch_rejected(branch):
    with pytest.raises(UnsafeQueryError):
        registered(f'WITH c AS (SELECT id FROM dbo.left_items UNION ALL {branch}) SELECT TOP (3) id FROM c')

@pytest.mark.parametrize('outer', ['SELECT id FROM c', 'SELECT TOP (11) id FROM c',
    'SELECT TOP (0) id FROM c', 'SELECT TOP (3) PERCENT id FROM c',
    'SELECT TOP (3) WITH TIES id FROM c'])
def test_union_cte_does_not_supply_outer_budget(outer):
    sql = f'WITH c AS (SELECT TOP (1) id FROM dbo.left_items UNION ALL SELECT TOP (1) id FROM dbo.right_items) {outer}'
    for validate in (registered, lambda q: validate_evidenced_read_only_sql(q,10,'tsql',REFS)):
        with pytest.raises(UnsafeQueryError):
            validate(sql)

def test_unwrapped_union_cannot_claim_first_branch_top_as_global_budget():
    sql='SELECT TOP (1) id FROM dbo.left_items UNION ALL SELECT id FROM dbo.right_items'
    for validate in (registered, lambda q: validate_evidenced_read_only_sql(q,10,'tsql',REFS),
                     lambda q: validate_read_only_sql(q,10,'tsql')):
        with pytest.raises(UnsafeQueryError):
            validate(sql)

@pytest.mark.parametrize('branch', [
    'SELECT id FROM dbo.unknown_items',
    'SELECT secret FROM dbo.right_items',
    'SELECT id INTO stolen FROM dbo.right_items',
    'DELETE FROM dbo.right_items',
    'UPDATE dbo.right_items SET id=1',
    'EXEC evil',
    'SELECT id FROM dbo.right_items; DROP TABLE dbo.left_items',
])
def test_shared_gate_checks_every_branch(branch):
    sql = f'WITH c AS (SELECT id FROM dbo.left_items UNION ALL {branch}) SELECT TOP (3) id FROM c'
    with pytest.raises(UnsafeQueryError):
        validate_evidenced_read_only_sql(sql, 10, 'tsql', REFS)


def test_three_nested_branches_preserve_all_physical_resources():
    sql = ('WITH c AS (SELECT id FROM dbo.left_items UNION ALL '
           'SELECT id FROM dbo.right_items WHERE EXISTS '
           '(SELECT id FROM portal.dbo.left_items)) SELECT TOP (2) id FROM c')
    resources = [dict(database=db, schema='dbo', table=table,
        columns=[dict(name='id', type='int')], source_sha256='a'*64,
        provenance='synthetic-test') for db, table in (
            ('warehouse','left_items'), ('warehouse','right_items'), ('portal','left_items'))]
    result = validate_registered_read_only_sql(sql,10,RegisteredNamespaceCatalog(resources),
        default_database='warehouse')
    assert len(result.resource_names) == len(result.lineage.physical_tables) == 3
    assert len(result.lineage.physical_leaves) == 3

@pytest.mark.parametrize('function', ['evil(id)', 'dbo.evil(id)', 'CHECKSUM(id)'])
def test_shared_set_branches_require_known_functions(function):
    sql = f'WITH c AS (SELECT id FROM dbo.left_items UNION ALL SELECT {function} AS id FROM dbo.right_items) SELECT TOP(3) id FROM c'
    with pytest.raises(UnsafeQueryError):
        validate_evidenced_read_only_sql(sql,10,'tsql',REFS)


def test_shared_set_branches_keep_supported_aggregates_casts_and_conditions():
    sql = ('WITH c AS (SELECT CAST(SUM(id) AS int) AS id FROM dbo.left_items '
           'UNION ALL SELECT CASE WHEN id>0 AND id<5 THEN ABS(id) ELSE 0 END AS id '
           'FROM dbo.right_items) SELECT TOP (3) id FROM c')
    result = validate_evidenced_read_only_sql(sql,10,'tsql',REFS)
    assert set(result.physical_tables) == {'left_items','right_items'}


@pytest.mark.parametrize('expression',["RIGHT(CAST(id AS nvarchar(20)),2)","LEFT(CAST(id AS nvarchar(20)),2)","SUBSTRING(CAST(id AS nvarchar(20)),1,2)","REPLACE(CAST(id AS nvarchar(20)),N'1',N'2')"])
def test_pure_string_functions_keep_branch_lineage(expression):
    sql=f'WITH c AS (SELECT CAST(id AS nvarchar(20)) AS id FROM dbo.left_items UNION ALL SELECT {expression} AS id FROM dbo.right_items) SELECT TOP(3) id FROM c'
    assert len(registered(sql).lineage.physical_tables)==2
    assert len(validate_evidenced_read_only_sql(sql,10,'tsql',REFS).physical_tables)==2
