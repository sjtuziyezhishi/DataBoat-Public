from types import SimpleNamespace
from report_agent.migration.source_context import related_source_queries


def test_shared_source_table_retains_neighbor_key_evidence_without_unrelated_queries():
    def source(identity, tables, sql):
        return SimpleNamespace(dataset_id=identity,name=identity,kind='sql',table_refs=tables,
            source_sql=sql,sql_sha256=identity+'-hash',connection_name='legacy')
    target=source('main',('demo_legacy.dbo.receivables',),'SELECT terminalCus FROM demo_legacy.dbo.receivables')
    neighbor=source('lookup',('demo_legacy.dbo.receivables','dbo.customer'),
        'SELECT c.Name FROM demo_legacy.dbo.receivables r JOIN dbo.customer c ON c.Code=r.terminalCus')
    unrelated=source('other',('dbo.payments',),'SELECT private_other FROM dbo.payments')
    result=related_source_queries((target,neighbor,unrelated),target)
    assert len(result['queries'])==1
    assert result['queries'][0]['source_sql']==neighbor.source_sql
    assert result['queries'][0]['source_connection_name']=='legacy'
    assert result['queries'][0]['shared_source_tables']==['demo_legacy.dbo.receivables']
    assert 'not' in result['scope']
