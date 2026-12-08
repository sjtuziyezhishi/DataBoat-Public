"""Formal broker preserves original row scope while transporting finite pages."""
import hashlib
import pytest
from report_agent.evaluation import registered_broker as b
from report_agent.evaluation.complete_relation import KEY,COUNT,POLICY
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog,validate_registered_read_only_sql


def test_complete_broker_keeps_authored_top_and_duplicate_multiplicity(tmp_path,monkeypatch):
    raw=b'<WorkBook><TableDataMap><TableData name="ds"><Connection><DatabaseName>test</DatabaseName></Connection><Query>SELECT TOP (3) id FROM dbo.items</Query></TableData></TableDataMap></WorkBook>'
    path=tmp_path/'candidate.cpt';path.write_bytes(raw)
    view={'id':'v','reference_dataset':'ds','candidate_dataset':'ds','ordered':False}
    resources=[{'database':'warehouse','schema':'dbo','table':'items','columns':[{'name':'id','type':'int'}],'source_sha256':'a'*64,'provenance':'synthetic'}]
    runtime={'transport_config':{'database':'warehouse'},'registry_resources':resources,
             'dataset_connections':{'candidate':{'test':'warehouse'}},'expected_address':'TEST-ENDPOINT'}
    config={'view_contracts':[view],'reference_cpt_sha256':b.sha(path),
        'resources':{'v':{'complete_result':{'policy':POLICY,'max_pages':3}}},'runtime':runtime}
    queries=[]
    key=lambda n:('4:1'+str(n)).encode('utf-16le').hex().upper()
    class Transport:
        def preflight(self):return {'connected':True,'database':'warehouse'}
        def fetch(self,sql,limit):
            queries.append(sql)
            if 'CONNECTIONPROPERTY' in sql:return [{'local_net_address':'TEST-ENDPOINT'}]
            validate_registered_read_only_sql(sql,limit,RegisteredNamespaceCatalog(resources),default_database='warehouse')
            if 'exact_query_rows' in sql:return [{'exact_query_rows':'3'}]
            assert 'TOP 3' in sql or 'TOP (3)' in sql
            return [] if key(2) in sql else [{KEY:key(1),COUNT:'2'},{KEY:key(2),COUNT:'1'}]
        def close(self):pass
    monkeypatch.setattr(b,'make_transport',lambda *args:Transport())
    request={'artifact_role':'candidate','views':[view],'cpt':str(path),'cpt_sha256':b.sha(path),
        'max_rows':2,'context':{'target_id':'test','data_version':'test','parameters':{}}}
    receipt=b.execute(request,config);table=receipt['views']['v']
    assert receipt['complete'] and not receipt['truncated']
    assert table['rows']==[[1],[2]] and table['row_multiplicities']==[2,1]
    assert table['complete_relation']['exact_row_count']==3
    assert table['complete_relation']['pages']==2
    assert len(queries)==4


def test_invalid_total_page_policy_fails_before_cpt_read():
    view={'id':'v'}
    config={'view_contracts':[view],'resources':{'v':{'complete_result':{'policy':POLICY,'max_pages':True}}}}
    with pytest.raises(ValueError,match='finite complete'):
        b.execute({'artifact_role':'candidate','views':[view]},config)
