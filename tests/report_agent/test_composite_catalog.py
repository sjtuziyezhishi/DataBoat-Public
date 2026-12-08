from types import SimpleNamespace
from decimal import Decimal
from datetime import date
import pytest

from report_agent.connectors.composite_catalog import CompositeCatalogTransport, _json_preview


def config():
    return {'kind': 'registered_composite_catalog_v1', 'profiles_file': '/private/profiles.json',
            'profile_id': 'reader', 'database': 'local', 'expected_address': 'local-server',
            'namespaces': [{'database': 'local', 'server': None, 'data_source': None,
                            'tables': ['orders']}]}


def test_generation_and_catalog_factory_accept_same_closed_transport(tmp_path):
    import json
    from report_agent.migration.generation_job import _load_feedback_transport_metadata
    from report_agent.evaluation.catalog_batch import _transport
    value=config();value['profiles_file']='profiles.json'
    path=tmp_path/'transport.json';path.write_text(json.dumps(value))
    snapshot,unavailable,_=_load_feedback_transport_metadata(path)
    assert unavailable is None
    assert json.loads(snapshot)['profiles_file']==str(tmp_path/'profiles.json')
    transport=_transport(path)
    assert isinstance(transport,CompositeCatalogTransport)


class Root:
    def __init__(self): self.calls = []
    def preflight(self): return {'connected': True, 'database': 'local'}
    def fetch(self, sql, limit):
        self.calls.append(sql)
        return [{'local_net_address': 'local-server'}]
    def _preview(self, sql, limit):
        self.calls.append(sql)
        if 'INFORMATION_SCHEMA.COLUMNS' in sql:
            fields = ['TABLE_NAME','COLUMN_NAME','DATA_TYPE','NUMERIC_PRECISION','NUMERIC_SCALE',
                      'ORDINAL_POSITION','IS_NULLABLE','CHARACTER_MAXIMUM_LENGTH','DATETIME_PRECISION','COLLATION_NAME']
            return {'data': {'columns': [{'columnName': c} for c in fields], 'rows': [
                ['orders','ID','bigint','19','0',1,'NO','__METADATA_NULL__','__METADATA_NULL__','0'],
                ['orders','Code','nvarchar','__METADATA_NULL__','__METADATA_NULL__',2,'YES','30','__METADATA_NULL__','1Latin1_General_CI_AS']]}}
        assert 'INFORMATION_SCHEMA.TABLES' in sql
        return {'data': {'columns': [{'columnName': c} for c in ['TABLE_SCHEMA', 'TABLE_NAME', 'TABLE_TYPE']],
                         'rows': [['dbo', 'orders', 'VIEW'], ['dbo', 'password_store', 'BASE TABLE']]}}
    def close(self): pass


def test_inventory_preserves_source_allowlist_without_reading_business_data():
    root = Root(); t = CompositeCatalogTransport(config(), root_transport=root)
    try:
        rows = t.fetch('SELECT TOP (5001) TABLE_SCHEMA,TABLE_NAME,TABLE_TYPE FROM INFORMATION_SCHEMA.TABLES ORDER BY TABLE_SCHEMA,TABLE_NAME', 5001)
        assert rows == [{'TABLE_SCHEMA': 'dbo', 'TABLE_NAME': 'orders', 'TABLE_TYPE': 'VIEW'}]
        assert not any('FROM [local].[dbo]' in sql for sql in root.calls)
    finally: t.close()


@pytest.mark.parametrize('change', [
    {'password': 'not-allowed'}, {'database': 'other'},
    {'namespaces': [{'database': 'other', 'server': None, 'data_source': None, 'tables': None}]},
    {'namespaces': [{'database': 'other', 'server': 'x]; EXEC x--', 'data_source': 'other', 'tables': None}]},
])
def test_invalid_or_inline_credential_config_refuses_before_connection(change):
    root = Root(); cfg = config(); cfg.update(change)
    with pytest.raises(ValueError): CompositeCatalogTransport(cfg, root_transport=root)
    assert root.calls == []


def frozen_row():
    return {'alias': 'orders', 'database': 'local', 'server': None, 'data_source': None,
            'table': 'orders', 'table_type': 'VIEW'}


def test_resume_preserves_frozen_alias_identity_and_view_kind():
    root = Root(); t = CompositeCatalogTransport(config(), root_transport=root)
    t.restore_namespace_inventory(SimpleNamespace(config={'physical_namespace_inventory': [frozen_row()]}))
    assert t.fetch('SELECT TOP (5001) TABLE_SCHEMA,TABLE_NAME,TABLE_TYPE FROM INFORMATION_SCHEMA.TABLES ORDER BY TABLE_SCHEMA,TABLE_NAME', 5001)[0]['TABLE_TYPE'] == 'VIEW'
    assert root.calls == []


@pytest.mark.parametrize('change', [{'database': 'unapproved'}, {'table': 'password_store'}, {'table_type': 'fake'}])
def test_resume_cannot_rebind_an_alias_to_another_source_or_table(change):
    row = frozen_row(); row.update(change); t = CompositeCatalogTransport(config(), root_transport=Root())
    with pytest.raises(ValueError):
        t.restore_namespace_inventory(SimpleNamespace(config={'physical_namespace_inventory': [row]}))


def test_metadata_templates_do_not_accept_extra_predicates_or_arbitrary_catalog_reads():
    root = Root(); t = CompositeCatalogTransport(config(), root_transport=root)
    with pytest.raises(ValueError):
        t.fetch('SELECT TOP (1) TABLE_SCHEMA,TABLE_NAME,TABLE_TYPE FROM INFORMATION_SCHEMA.TABLES WHERE 1=1', 1)
    assert root.calls == []


def test_preview_values_are_lossless_json_and_not_financial_certification():
    assert _json_preview({'amount': Decimal('1.230000'), 'day': date(2020, 1, 2), 'x': 0.1}) == {
        'amount': '1.230000', 'day': '2020-01-02',
        'x': {'physical_type': 'float', 'ieee_hex': (0.1).hex()}}


def test_fixed_unicode_metadata_capture_and_registered_sample_share_full_columns():
    class Data:
        def __init__(self, cfg, *, catalog, remote_routes):
            assert catalog._entries[('local', 'dbo', 'orders')] == ('id', 'code')
            assert not remote_routes
        def fetch(self, sql, limit):
            assert '[local].[dbo].[orders]' in sql and limit == 1
            return [{'Code': 'A'}]
        def close(self): pass
    t = CompositeCatalogTransport(config(), root_transport=Root(), data_factory=Data)
    try:
        rows = t.fetch("SELECT TOP (5001) TABLE_SCHEMA,TABLE_NAME,COLUMN_NAME,DATA_TYPE,ORDINAL_POSITION FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=N'dbo' AND TABLE_NAME=N'orders' ORDER BY ORDINAL_POSITION", 5001)
        assert [r['COLUMN_NAME'] for r in rows] == ['ID', 'Code']
        assert t.fetch('SELECT TOP (1) Code FROM orders', 1) == [{'Code': 'A'}]
    finally: t.close()


def test_metadata_cannot_hide_a_second_statement():
    root = Root(); t = CompositeCatalogTransport(config(), root_transport=root)
    with pytest.raises(ValueError, match='one'):
        t.fetch('SELECT TOP (5001) TABLE_SCHEMA,TABLE_NAME,TABLE_TYPE FROM INFORMATION_SCHEMA.TABLES ORDER BY TABLE_SCHEMA,TABLE_NAME; DROP TABLE orders', 5001)
    assert root.calls == []
