import pytest
import sqlglot
from report_agent.execution.recursive_cte import normalize_tsql_recursive_ctes
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog, validate_registered_read_only_sql
from report_agent.execution.safety import UnsafeQueryError


def check(sql):
    catalog=RegisteredNamespaceCatalog([{'database':'warehouse','schema':'dbo','table':'items',
        'columns':[{'name':'id','type':'int'},{'name':'value','type':'nvarchar'}],
        'source_sha256':'a'*64,'provenance':'synthetic'}])
    return validate_registered_read_only_sql(sql,10,catalog,default_database='warehouse')


def test_recursive_union_keeps_both_physical_branches():
    sql='WITH c AS (SELECT id FROM dbo.items UNION ALL SELECT i.id FROM c JOIN dbo.items i ON i.id=c.id) SELECT TOP(10) id FROM c'
    result=check(sql)
    assert result.resource_names == (('warehouse','dbo','items'),)
    assert len(result.lineage.physical_tables)==1
    assert {leaf.column for leaf in result.lineage.physical_leaves}=={'id'}
    assert result.original_sql==sql


@pytest.mark.parametrize('sql',[
 'WITH c AS (SELECT id FROM dbo.items UNION ALL SELECT x.id FROM c JOIN secret x ON x.id=c.id) SELECT TOP(10) id FROM c',
 'WITH c AS (SELECT id FROM dbo.items UNION ALL SELECT x.secret FROM c JOIN dbo.items x ON x.id=c.id) SELECT TOP(10) id FROM c',
 'WITH c AS (SELECT id FROM dbo.items UNION ALL SELECT id FROM unknown.dbo.c) SELECT TOP(10) id FROM c',
 'WITH c AS (SELECT id FROM d UNION ALL SELECT id FROM c), d AS (SELECT id FROM c) SELECT TOP(10) id FROM c',
 'WITH c AS (SELECT id FROM d), d AS (SELECT id FROM dbo.items) SELECT TOP(10) id FROM c',
 'WITH c AS (SELECT id FROM dbo.items UNION ALL SELECT id,value FROM c) SELECT TOP(10) id FROM c',
])
def test_recursive_cte_preserves_fail_closed_validation(sql):
    with pytest.raises((UnsafeQueryError,ValueError)):
        check(sql)


def test_annotation_does_not_change_tsql_or_qualified_self_names():
    sql='WITH c AS (SELECT id FROM dbo.items UNION ALL SELECT id FROM dbo.c) SELECT TOP 10 id FROM c'
    tree=sqlglot.parse_one(sql,read='tsql')
    before=tree.sql(dialect='tsql')
    assert normalize_tsql_recursive_ctes(tree).sql(dialect='tsql')==before
    assert not tree.args['with_'].args.get('recursive')
