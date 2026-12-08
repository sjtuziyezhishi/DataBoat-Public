import hashlib

import pytest

from report_agent.evaluation import registered_broker as broker


def test_reference_guard_keeps_reference_database_for_different_candidate_connection(tmp_path,monkeypatch):
    path=tmp_path/'input.cpt';query='SELECT id FROM warehouse.dbo.items'
    path.write_text('<WorkBook><TableDataMap><TableData name="ds"><Connection><DatabaseName>candidate</DatabaseName></Connection><Query>'+query+'</Query></TableData></TableDataMap></WorkBook>')
    guard='SELECT COUNT(*) AS violations FROM dbo.items WHERE id < 0'
    resources=[{'database':'warehouse','schema':'dbo','table':'items','columns':[{'name':'id','type':'int','ordinal_position':1}],
                'source_sha256':'a'*64,'provenance':'synthetic'}]
    spec={'id':'v','reference_dataset':'ds','candidate_dataset':'ds','ordered':False}
    config={'view_contracts':[spec],'reference_cpt_sha256':broker.sha(path),'allow_generated_candidates':True,
        'candidate_aliases':{'v':'ds'},'resources':{'v':{'query_sha256':hashlib.sha256(query.encode()).hexdigest(),
        'reference_preconditions':[{'id':'no-negative','query':guard,'query_sha256':hashlib.sha256(guard.encode()).hexdigest(),'purpose':'synthetic'}]}},
        'runtime':{'transport_config':{'database':'host'},'registry_resources':resources,
        'dataset_connections':{'reference':{'original':'warehouse'},'candidate':{'candidate':'host'}},'expected_address':'TEST'}}
    class Transport:
        def __init__(self,*a,**kw):pass
        def preflight(self):return {'connected':True,'database':'host'}
        def fetch(self,sql,limit):
            if 'CONNECTIONPROPERTY' in sql:return [{'local_net_address':'TEST'}]
            if 'violations' in sql:return [{'violations':'10'}]
            if 'exact_query_rows' in sql:return [{'exact_query_rows':'1'}]
            return [{'id':'11'}]
        def close(self):pass
    monkeypatch.setattr(broker,'RegisteredFineReportReadonlyTransport',Transport)
    request={'artifact_role':'candidate','views':[spec],'cpt':str(path),'cpt_sha256':broker.sha(path),
             'max_rows':10,'context':{'target_id':'synthetic','data_version':'v1','parameters':{}}}
    assert broker.execute(request,config)['complete'] is True


@pytest.mark.parametrize('observations,phase', [([2],'before'),([0,2],'after')])
def test_broker_must_not_ignore_failed_reference_constraints(tmp_path,monkeypatch,observations,phase):
    path=tmp_path/'input.cpt'
    query='SELECT id FROM dbo.items'
    path.write_text('<WorkBook><TableDataMap><TableData name="ds"><Connection><DatabaseName>test</DatabaseName></Connection><Query>'+query+'</Query></TableData></TableDataMap></WorkBook>')
    guard='SELECT COUNT(*) AS violations FROM dbo.items WHERE id < 0'
    resources=[{'database':'warehouse','schema':'dbo','table':'items',
        'columns':[{'name':'id','type':'int','ordinal_position':1}],
        'source_sha256':'a'*64,'provenance':'synthetic test'}]
    spec={'id':'v','reference_dataset':'ds','candidate_dataset':'ds','ordered':False}
    config={'view_contracts':[spec],'reference_cpt_sha256':broker.sha(path),
        'resources':{'v':{'query_sha256':hashlib.sha256(query.encode()).hexdigest(),
            'reference_preconditions':[{'id':'no-negative','query':guard,
                'query_sha256':hashlib.sha256(guard.encode()).hexdigest(),'purpose':'synthetic test'}]}},
        'runtime':{'transport_config':{'database':'warehouse'},'registry_resources':resources,
            'dataset_connections':{'reference':{'test':'warehouse'}},'expected_address':'TEST-ENDPOINT',
            'query_closure_budget':{'table_budget':1,'max_schema_records':1}}}
    calls=[];closed=[];values=iter(observations)
    class Transport:
        def __init__(self,*a,**kw):pass
        def preflight(self):return {'connected':True,'database':'warehouse'}
        def fetch(self,sql,limit):
            calls.append(sql)
            if 'CONNECTIONPROPERTY' in sql:return [{'local_net_address':'TEST-ENDPOINT'}]
            if 'violations' in sql:return [{'violations':'1'+str(next(values))}]
            if 'exact_query_rows' in sql:return [{'exact_query_rows':'1'}]
            return [{'id':'11'}]
        def close(self):closed.append(True)
    monkeypatch.setattr(broker,'RegisteredFineReportReadonlyTransport',Transport)
    request={'artifact_role':'reference','views':[spec],'cpt':str(path),
        'cpt_sha256':broker.sha(path),'max_rows':10,
        'context':{'target_id':'synthetic','data_version':'v1','parameters':{}}}
    with pytest.raises(ValueError,match='precondition') as error:broker.execute(request,config)
    failure=broker.blocked_receipt(request,error.value)
    assert failure['diagnostic']['category']=='reference_contract_precondition_failed'
    assert failure['reference_precondition_failure'][-1]['phase']==phase
    assert failure['reference_precondition_failure'][-1]['observed']['rows']==[[2]]
    assert closed==[True]
    if phase=='before':assert len(calls)==2
