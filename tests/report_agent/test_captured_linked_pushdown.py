"""Synthetic registered transport checks; no native connection or remote calls."""
import json

import pytest
import sqlglot

from report_agent.connectors.captured_linked import CapturedLinkedReadonlyTransport
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog
from report_agent.execution.report_query_scope import prepare_report_query
from report_agent.reporting.namespace_binding import bind_physical_namespaces
from report_agent.requirements.contracts import artifact_hash


REFS = ['schema:u9:table:dbo.Orders', 'schema:u9:column:dbo.Orders.Code']


@pytest.fixture
def transport(tmp_path, monkeypatch):
    from report_agent.connectors.registered_native import RegisteredNativeReadonlyTransport
    def initialize(self, config, *, catalog, **kwargs):
        self.config = config
        self.catalog = catalog
    monkeypatch.setattr(RegisteredNativeReadonlyTransport, '__init__', initialize)
    capture = {'state':'measured', 'complete':True, 'server':'DW', 'database':'Warehouse',
        'route':{'data_source':'synthetic-source'},
        'rows':[{'TABLE_NAME':'Orders', 'COLUMN_NAME':'Code', 'DATA_TYPE':'nvarchar'}]}
    path = tmp_path/'columns.json'
    path.write_text(json.dumps(capture), encoding='utf8')
    route = {'server':'DW', 'database':'Warehouse', 'data_source':'synthetic-source',
        'capture_file':str(path), 'capture_sha256':artifact_hash(capture)}
    resource = {'database':'Warehouse', 'schema':'dbo', 'table':'Orders',
        'source_sha256':'a'*64, 'provenance':'synthetic full captured schema',
        'columns':[{'name':'Code', 'type':'nvarchar'}]}
    value = CapturedLinkedReadonlyTransport({'database':'Gateway'},
        catalog=RegisteredNamespaceCatalog([resource]), route=route)
    monkeypatch.setattr('report_agent.connectors.captured_linked.probe_linked_server_inventory',
        lambda _: {'rows':[{'name':'DW', 'server_id':1, 'data_source':'synthetic-source'}]})
    value.calls = []
    def preview(sql, limit):
        value.calls.append((sql, limit))
        return {'data':{'columns':[{'columnName':'Code'}], 'rows':[['synthetic']]}}
    value._preview = preview
    value.binding = {'alias':'Orders', 'server':'DW', 'resource':resource}
    return value


def physical_probe(transport, sql):
    probe = prepare_report_query(sql, REFS, 20)['probe_sql']
    return bind_physical_namespaces(probe, [transport.binding], REFS, 20, include_servers=False)


@pytest.mark.parametrize('sql', [
    'SELECT TRY_CAST(o.Code AS bigint) AS Code FROM dbo.Orders o JOIN dbo.Orders p ON p.Code=o.Code',
    'WITH joined AS (SELECT o.Code AS Code FROM dbo.Orders o JOIN dbo.Orders p ON p.Code=o.Code) '
        'SELECT j.Code AS Code FROM joined j',
    'SELECT grouped.Code AS Code FROM (SELECT o.Code AS Code FROM dbo.Orders o GROUP BY o.Code) grouped',
    'WITH grouped AS (SELECT o.Code AS Code FROM dbo.Orders o GROUP BY o.Code) '
        'SELECT grouped.Code AS Code FROM grouped',
    'SELECT o.Code AS Code FROM dbo.Orders o WHERE EXISTS '
        '(SELECT p.Code AS Code FROM dbo.Orders p JOIN dbo.Orders q ON q.Code=p.Code WHERE p.Code=o.Code)',
])
def test_join_or_group_in_any_select_scope_pushes_exact_bounded_probe(transport, sql):
    physical = physical_probe(transport, sql)
    canonical = sqlglot.parse_one(physical, read='tsql').sql(dialect='tsql', comments=False)
    assert transport.fetch(physical, 20) == [{'Code':'synthetic'}]
    assert transport.calls == [("SELECT TOP (20) * FROM OPENQUERY([DW], '"+
        canonical.replace("'", "''")+"')", 20)]
    if 'TRY_CAST' in sql:
        assert 'TRY_CAST' in transport.calls[0][0]


@pytest.mark.parametrize('sql', [
    'SELECT o.Code AS Code FROM dbo.Orders o',
    "SELECT o.Code AS Code FROM dbo.Orders o WHERE o.Code=N'JOIN GROUP BY'",
    'SELECT ROW_NUMBER() OVER (ORDER BY o.Code) AS Code FROM dbo.Orders o',
])
def test_simple_queries_literals_and_window_only_keep_existing_route(transport, sql):
    physical = physical_probe(transport, sql)
    transport.fetch(physical, 20)
    actual, limit = transport.calls[0]
    assert limit == 20
    assert 'OPENQUERY' not in actual
    assert '[DW].[Warehouse].[dbo].[Orders]' in actual


def test_nested_pushdown_preserves_escaped_values_and_result_limit(transport):
    sql = "SELECT o.Code AS Code FROM dbo.Orders o JOIN dbo.Orders p ON p.Code=o.Code WHERE o.Code=N'O''Reilly'"
    transport.fetch(physical_probe(transport, sql), 20)
    actual, limit = transport.calls[0]
    assert actual.startswith('SELECT TOP (20) * FROM OPENQUERY([DW], ')
    assert "N''O''''Reilly''" in actual
    assert limit == 20


@pytest.mark.parametrize('byte_count,expected_pushdown', [(7900, True), (7901, False)])
def test_utf8_serialized_byte_boundary_preserves_existing_long_query_route(transport, byte_count, expected_pushdown):
    template = "SELECT o.Code AS Code FROM dbo.Orders o JOIN dbo.Orders p ON p.Code=o.Code WHERE o.Code=N'{}'"
    empty = sqlglot.parse_one(physical_probe(transport, template.format('')), read='tsql').sql(dialect='tsql', comments=False)
    count = byte_count-len(empty.encode('utf8'))
    value = '界'*(count//3)+'a'*(count%3)
    physical = physical_probe(transport, template.format(value))
    canonical = sqlglot.parse_one(physical, read='tsql').sql(dialect='tsql', comments=False)
    assert len(canonical.encode('utf8')) == byte_count
    transport.fetch(physical, 20)
    actual, limit = transport.calls[0]
    assert ('OPENQUERY' in actual) is expected_pushdown
    assert limit == 20
    if expected_pushdown:
        assert canonical.replace("'", "''") in actual
    else:
        assert '[DW].[Warehouse].[dbo].[Orders]' in actual
        assert value in actual


@pytest.mark.parametrize('sql', [
    'SELECT TOP (20) o.Code AS Code FROM Other.dbo.Orders o JOIN Warehouse.dbo.Orders p ON p.Code=o.Code',
    'SELECT TOP (20) o.Missing AS Code FROM Warehouse.dbo.Orders o JOIN Warehouse.dbo.Orders p ON p.Code=o.Code',
    'SELECT TOP (20) Code AS Code FROM Warehouse.dbo.Unregistered',
    "SELECT TOP (20) Code FROM OPENQUERY(DW, 'SELECT Code FROM Warehouse.dbo.Orders')",
    'SELECT TOP (20) Code FROM Warehouse.dbo.Orders; EXEC remote_query',
])
def test_new_pushdown_never_bypasses_source_column_or_statement_gate(transport, sql):
    with pytest.raises(ValueError):
        transport.fetch(sql, 20)
    assert transport.calls == []


def test_nested_pushdown_still_rejects_live_link_endpoint_change(transport, monkeypatch):
    physical = physical_probe(transport, 'SELECT o.Code AS Code FROM dbo.Orders o JOIN dbo.Orders p ON p.Code=o.Code')
    monkeypatch.setattr('report_agent.connectors.captured_linked.probe_linked_server_inventory',
        lambda _: {'rows':[{'name':'DW', 'server_id':1, 'data_source':'changed'}]})
    with pytest.raises(ValueError, match='endpoint changed'):
        transport.fetch(physical, 20)
    assert transport.calls == []
