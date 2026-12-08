import pytest
import sqlglot
from sqlglot import exp

from report_agent.reporting.namespace_binding import bind_physical_namespaces


def bindings():
    return [{'alias': 'header', 'server': None, 'resource': {
        'database': 'local', 'schema': 'dbo', 'table': 'delivery_header',
        'columns': [{'name': 'ID', 'type': 'bigint'}, {'name': 'Item', 'type': 'bigint'}],
        'source_sha256': 'a' * 64, 'provenance': 'synthetic complete metadata'}},
        {'alias': 'item', 'server': 'existing-link', 'resource': {
        'database': 'erp', 'schema': 'dbo', 'table': 'ItemMaster',
        'columns': [{'name': 'ID', 'type': 'bigint'}, {'name': 'Name', 'type': 'nvarchar'}],
        'source_sha256': 'b' * 64, 'provenance': 'synthetic complete metadata'}}]


def refs():
    return ['schema:u9:table:dbo.' + n for n in ['header', 'item']] + [
        'schema:u9:column:dbo.' + n + '.' + c for n, cs in
        [('header', ['ID', 'Item']), ('item', ['ID', 'Name'])] for c in cs]


def test_binds_only_registered_sources_preserving_parameters_and_row_scope():
    sql = 'SELECT h.ID,i.Name FROM dbo.header h JOIN dbo.item i ON i.ID=h.Item WHERE h.ID=@document'
    result = bind_physical_namespaces(sql, bindings(), refs(), 10)
    tree = sqlglot.parse_one(result, read='tsql')
    assert [p.name for p in tree.find_all(exp.Parameter)] == ['document']
    assert tree.args.get('limit') is None
    assert '[local].[dbo].[delivery_header] AS h' in result
    assert '[existing-link].[erp].[dbo].[ItemMaster] AS i' in result
    assert 'i.ID = h.Item' in result


def test_cpt_compiler_materializes_registered_aliases_without_business_sql_changes():
    from report_agent.reporting.finereport_parameters import compile_finereport_query
    from report_agent.execution.report_query_scope import REPORT_SCOPE_MODE
    result=compile_finereport_query('SELECT h.ID FROM header h WHERE h.ID=@document',refs(),10,
        parameter_types={'document':'nvarchar(max)'},query_scope_mode=REPORT_SCOPE_MODE,
        namespace_bindings=bindings())
    assert '[local].[dbo].[delivery_header] AS h' in result
    assert 'DECLARE @document' in result


def test_cte_names_are_not_mistaken_for_physical_sources():
    sql = 'WITH item AS (SELECT h.ID FROM header h) SELECT ID FROM item'
    result = bind_physical_namespaces(sql, bindings(), refs(), 10)
    assert result.count('delivery_header') == 1
    assert 'ItemMaster' not in result


@pytest.mark.parametrize('sql', [
    'SELECT TOP (1) secret FROM header',
    'SELECT TOP (1) ID FROM unknown',
    'SELECT TOP (1) ID FROM other.dbo.header',
    'DELETE FROM header',
    'SELECT TOP (1) ID FROM header; DELETE FROM header',
    'SELECT TOP (1) * FROM header',
])
def test_unregistered_columns_namespaces_writes_and_stars_still_refuse(sql):
    with pytest.raises(ValueError):
        bind_physical_namespaces(sql, bindings(), refs(), 10)


def test_cropped_metadata_and_overbudget_sources_refuse():
    with pytest.raises(ValueError, match='Complete'):
        bind_physical_namespaces('SELECT TOP (1) ID FROM header', bindings(), refs()[:-3], 10)
    with pytest.raises(ValueError, match='budget'):
        bind_physical_namespaces('SELECT h.ID FROM header h JOIN item i ON i.ID=h.Item',
                                 bindings(), refs(), 10, table_budget=1)


def test_constant_placeholder_requires_no_physical_binding():
    assert 'WHERE 1 = 0' in bind_physical_namespaces(
        'SELECT TOP (10) CAST(NULL AS nvarchar(max)) AS pending WHERE 1=0', [], [], 10)


def test_credential_columns_remain_in_full_schema_but_never_become_value_queries():
    rows = bindings(); rows[0]['resource']['columns'].append({'name': 'PasswordHash', 'type': 'nvarchar'})
    schema = refs() + ['schema:u9:column:dbo.header.PasswordHash']
    assert 'delivery_header' in bind_physical_namespaces('SELECT TOP (1) ID FROM header', rows, schema, 10)
    with pytest.raises(ValueError, match='Credential'):
        bind_physical_namespaces('SELECT TOP (1) PasswordHash FROM header', rows, schema, 10)
