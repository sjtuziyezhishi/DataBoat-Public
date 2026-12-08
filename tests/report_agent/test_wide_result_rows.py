import pytest
import sqlglot
from report_agent.evaluation.registered_broker import serialize_query, convert


def frame(values):
    return ''.join(str(len(v.encode('utf-16-le'))//2)+':'+v for v in values)


def test_wide_row_preserves_columns_unicode_trailing_spaces_null_and_empty():
    cols=[{'name':'c'+str(i),'type':'text'} for i in range(101)]
    values=['0','1','1x:😀  ']+['1a']*98
    actual=convert([{'__evoquery_row':frame(values)}],cols)
    assert actual['rows']==[[None,'','x:😀  ']+['a']*98]
    tree=sqlglot.parse_one('SELECT '+','.join('v AS c'+str(i) for i in range(101))+' FROM dbo.t',read='tsql')
    sql=serialize_query(tree,cols,10)
    outer=sqlglot.parse_one(sql,read='tsql')
    assert len(outer.expressions)==1
    assert outer.expressions[0].alias=='__evoquery_row'
    assert 'DATALENGTH' in sql and 'VARCHAR(MAX)' in sql
    assert 'CONCAT(' not in sql
    from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog, validate_registered_read_only_sql
    catalog=RegisteredNamespaceCatalog([{'database':'fixture','schema':'dbo','table':'t',
        'columns':[{'name':'v','type':'nvarchar','ordinal_position':1}],
        'source_sha256':'a'*64,'provenance':'synthetic'}])
    validate_registered_read_only_sql(sql,11,catalog,default_database='fixture')


@pytest.mark.parametrize('bad',['','01:0','1:','9:x','x:abc','1:0extra'])
def test_invalid_wide_frame_never_becomes_complete_result(bad):
    cols=[{'name':'c'+str(i),'type':'text'} for i in range(101)]
    with pytest.raises(ValueError):convert([{'__evoquery_row':bad}],cols)


def test_unordered_wrapper_does_not_inject_offset_and_keeps_authored_top():
    from report_agent.evaluation.registered_broker import count_query
    source=sqlglot.parse_one('SELECT v FROM dbo.t WHERE v IS NOT NULL ORDER BY v',read='tsql')
    before=source.sql(dialect='tsql')
    for query in [serialize_query(source,[{'name':'v','type':'text'}],10),count_query(source)]:
        assert 'OFFSET' not in query and 'ORDER BY' not in query
        assert 'WHERE NOT v IS NULL' in query
    assert source.sql(dialect='tsql')==before
    limited=sqlglot.parse_one('SELECT TOP(3) v FROM dbo.t ORDER BY v DESC',read='tsql')
    for query in [serialize_query(limited,[{'name':'v','type':'text'}],10),count_query(limited)]:
        assert 'TOP 3' in query and 'ORDER BY v DESC' in query and 'OFFSET' not in query


def test_original_recursion_option_stays_on_executable_outer_query_only():
    from report_agent.evaluation.registered_broker import count_query
    source=sqlglot.parse_one('WITH x AS (SELECT v FROM dbo.t) SELECT v FROM x OPTION(MAXRECURSION 0)',read='tsql')
    before=source.sql(dialect='tsql')
    for query in [serialize_query(source,[{'name':'v','type':'text'}],10),count_query(source)]:
        tree=sqlglot.parse_one(query,read='tsql')
        assert len(tree.args.get('options',[]))==1
        assert all(not s.args.get('options') for s in tree.find_all(sqlglot.exp.Select) if s is not tree)
        assert query.count('MAXRECURSION')==1
    assert source.sql(dialect='tsql')==before
