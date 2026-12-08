import hashlib
import json

import pytest

from report_agent.evaluation.scratch_linked_source import OriginalLinkedSnapshotSource


def source(tmp_path, monkeypatch):
    identity = {'database': 'local', 'profile_id': 'synthetic-profile', 'identity_mode': 'strict_reader'}
    capture = {'state': 'measured', 'complete': True, 'server': 'ERP-X', 'database': 'remote',
               'schema': 'dbo', 'tables': ['source'], 'identity': identity,
               'route': {'name': 'ERP-X', 'data_source': '192.0.2.8'},
               'rows': [{'TABLE_NAME': 'source', 'COLUMN_NAME': 'id', 'DATA_TYPE': 'int', 'ORDINAL_POSITION': 1}]}
    capture['capture_sha256'] = hashlib.sha256(json.dumps(capture, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    raw = json.dumps(capture).encode()
    path = tmp_path / 'capture.json'
    path.write_bytes(raw)

    class Transport:
        def __init__(self): self.executed = []
        def preflight(self): return dict(identity)
        def _preview(self, sql, limit):
            self.executed.append(sql)
            return {'data': {'columns': [{'columnName': 'id'}], 'rows': [[7]]}}

    transport = Transport()
    inventory = {'rows': [{'name': 'ERP-X', 'server_id': 1, 'data_source': '192.0.2.8'}], 'query_sha256': 'a' * 64}
    monkeypatch.setattr('report_agent.evaluation.scratch_linked_source.probe_linked_server_inventory', lambda transport: inventory)
    result = OriginalLinkedSnapshotSource(transport, capture_file=path, capture_sha256=hashlib.sha256(raw).hexdigest(), server='ERP-X', database='remote')
    return result, transport, inventory, path


def test_original_linked_select_is_sent_byte_for_byte(tmp_path, monkeypatch):
    instance, transport, inventory, path = source(tmp_path, monkeypatch)
    sql = 'SELECT TOP (1) x.id FROM [ERP-X].[remote].dbo.source AS x'
    assert instance.fetch(sql, 1) == [{'id': 7}]
    assert transport.executed == [sql]
    assert instance.last_receipt['sql_rewritten'] is False
    assert instance.last_receipt['business_correctness_verified'] is False


@pytest.mark.parametrize('sql', [
    'SELECT TOP (1) id FROM remote.dbo.source',
    'SELECT TOP (1) id FROM [erp-x].[remote].dbo.source',
    'SELECT TOP (1) id FROM [ERP-X].[other].dbo.source',
    'SELECT TOP (1) missing FROM [ERP-X].[remote].dbo.source',
    'SELECT TOP (1) * FROM [ERP-X].[remote].dbo.source',
    'SELECT TOP (1) id INTO local_copy FROM [ERP-X].[remote].dbo.source',
    'SELECT TOP (1) id FROM [ERP-X].[remote].dbo.unknown',
    'SELECT id FROM [ERP-X].[remote].dbo.source',
    'EXEC sp_help;',
    'DELETE FROM [ERP-X].[remote].dbo.source;',
])
def test_no_namespace_remaps_or_gate_bypasses(tmp_path, monkeypatch, sql):
    instance, transport, inventory, path = source(tmp_path, monkeypatch)
    with pytest.raises((ValueError, RuntimeError)):
        instance.fetch(sql, 1)
    assert transport.executed == []


def test_live_route_change_refuses_business_read(tmp_path, monkeypatch):
    instance, transport, inventory, path = source(tmp_path, monkeypatch)
    inventory['rows'][0]['data_source'] = '192.0.2.9'
    with pytest.raises(ValueError, match='endpoint changed'):
        instance.fetch('SELECT TOP (1) id FROM [ERP-X].[remote].dbo.source', 1)
    assert transport.executed == []


def test_source_identity_change_refuses_business_read(tmp_path, monkeypatch):
    instance, transport, inventory, path = source(tmp_path, monkeypatch)
    transport.preflight = lambda: {'database': 'different'}
    with pytest.raises(ValueError, match='identity changed'):
        instance.fetch('SELECT TOP (1) id FROM [ERP-X].[remote].dbo.source', 1)
    assert transport.executed == []
