import pytest
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog, validate_registered_read_only_sql
from report_agent.execution.safety import UnsafeQueryError
from report_agent.connectors.registered_finereport import RegisteredFineReportReadonlyTransport


def catalog():
    return RegisteredNamespaceCatalog([
        {'database': db, 'schema': 'dbo', 'table': 'items',
         'columns': [{'name': 'id', 'type': 'int'}, {'name': 'value', 'type': 'nvarchar'}],
         'source_sha256': 'a'*64, 'provenance': 'synthetic-test'}
        for db in ('warehouse', 'portal')])


def check(sql):
    return validate_registered_read_only_sql(sql, 10, catalog(), default_database='warehouse')


def test_join_original_and_distinct_names():
    sql = 'SELECT TOP (10) p.id, w.value FROM portal.dbo.items p JOIN warehouse.dbo.items w ON p.id=w.id'
    result = check(sql)
    assert result.original_sql == sql
    assert len(result.lineage.physical_tables) == 2
    assert len(set(result.lineage.physical_tables)) == 2
    assert len(result.resource_names) == 2


def test_cte_and_default_database():
    result = check('WITH c AS (SELECT id FROM dbo.items) SELECT TOP (2) id FROM c')
    assert result.resource_names == (('warehouse', 'dbo', 'items'),)

def test_qualified_physical_source_and_same_name_cte_remain_distinct():
    result=check('WITH items AS (SELECT id FROM portal.dbo.items) SELECT TOP(2) id FROM items')
    assert result.resource_names==(('portal','dbo','items'),)
    assert len(result.lineage.physical_tables)==1


@pytest.mark.parametrize('sql', [
    "SELECT TOP (2) CASE WHEN id=1 AND (value='a' OR value IS NULL) THEN ISNULL(value,'x') ELSE 'z' END AS label FROM dbo.items",
    'SELECT TOP (2) id, ROW_NUMBER() OVER (ORDER BY id) AS rn FROM dbo.items',
    'SELECT TOP (2) w.id FROM dbo.items w WHERE EXISTS (SELECT p.id FROM portal.dbo.items p WHERE p.id=w.id AND p.value IS NOT NULL)',
    "SELECT TOP (1) CONNECTIONPROPERTY('local_net_address') AS address",
])
def test_safe_structures_and_connection_metadata(sql):
    assert check(sql).original_sql == sql


@pytest.mark.parametrize('sql', [
    'SELECT TOP (1) id FROM other.dbo.items',
    'SELECT TOP (1) id FROM portal.evil.items',
    'SELECT TOP (1) secret FROM portal.dbo.items',
    'SELECT TOP (1) id FROM server.portal.dbo.items',
    'SELECT TOP (1) dbo.evil(id) FROM dbo.items',
    'SELECT TOP (1) evil(id) FROM dbo.items',
    "SELECT TOP (1) CASE WHEN id=1 THEN evil(value) ELSE '' END AS bad FROM dbo.items",
    "SELECT TOP (1) CONNECTIONPROPERTY('unknown') AS bad",
    "SELECT TOP (1) * FROM OPENQUERY(server, 'SELECT id FROM items')",
    'SELECT id FROM dbo.items',
    'SELECT TOP (100) id FROM dbo.items',
    'SELECT TOP (1) PERCENT id FROM dbo.items',
    'WITH c AS (SELECT id FROM dbo.items) SELECT TOP (1) WITH TIES id FROM c',
    'SELECT TOP (1) id INTO stolen FROM dbo.items',
    'SELECT TOP (1) id FROM dbo.items; DELETE FROM dbo.items',
    'SELECT TOP (1) * FROM dbo.items',
    'SELECT TOP (1) id FROM dbo.items WHERE id=@id',
    'WITH items AS (SELECT id FROM portal.dbo.stolen) SELECT TOP (1) id FROM items',
])
def test_adversarial(sql):
    with pytest.raises(UnsafeQueryError):
        check(sql)


def test_transport_preserves_original_and_preflight():
    transport = RegisteredFineReportReadonlyTransport(
        {'base_url': 'http://127.0.0.1:1234', 'connection_name': 'TEST', 'database': 'warehouse'}, catalog=catalog())
    calls = []
    def preview(sql, limit):
        calls.append((sql, limit))
        return {'data': {'columns': [{'columnName': 'current_database'}], 'rows': [['warehouse']]}}
    transport._preview = preview
    assert transport.preflight()['connected']
    sql = 'SELECT TOP (1) id FROM portal.dbo.items'
    transport.fetch(sql, 1)
    assert calls[-1] == (sql, 1)
    transport._preview = lambda *_: {'data': {'columns': [{'columnName': 'id'}], 'rows': [[1, 2]]}}
    with pytest.raises(ValueError, match='shape'):
        transport.fetch(sql, 1)
