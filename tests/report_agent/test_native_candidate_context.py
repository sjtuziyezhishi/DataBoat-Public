"""Measured native candidate context is opt-in and bound to actual execution."""
import hashlib
import pytest
from report_agent.evaluation import registered_broker as b


def test_context_probe_refuses_non_native_before_any_metadata():
    with pytest.raises(ValueError,match='registered native'):
        b.measure_native_context(object(),{}, {'database':'warehouse'})


def test_native_candidate_requires_clock_and_records_before_after(tmp_path,monkeypatch):
    raw=b'<WorkBook><TableDataMap><TableData name="ds"><Connection><DatabaseName>test</DatabaseName></Connection><Query>SELECT GETDATE() AS stamp</Query></TableData></TableDataMap></WorkBook>'
    path=tmp_path/'candidate.cpt';path.write_bytes(raw)
    view={'id':'v','reference_dataset':'ds','candidate_dataset':'ds','ordered':False}
    config={'view_contracts':[view],'reference_cpt_sha256':b.sha(path),
        'resources':{'v':{'reference_scratch':{'policy':'native_bound_batch_measured'}}},
        'runtime':{'transport_kind':'registered_native_odbc','transport_config':{'database':'warehouse'},
            'registry_resources':[], 'dataset_connections':{'candidate':{'test':'warehouse'}},
            'expected_address':'TEST-ENDPOINT'}}
    request={'artifact_role':'candidate','views':[view],'cpt':str(path),'cpt_sha256':b.sha(path),
        'max_rows':10,'context':{'target_id':'test','data_version':'test','parameters':{}}}
    with pytest.raises(ValueError,match='shared measured'):
        b.execute(request,config)
    clock={'clock_policy':'shared_evaluator_anchor','local_datetime':'2026-11-12T12:34:56.123'}
    request['context']['measured_execution']=clock
    calls=[]
    class Transport:
        def preflight(self):return {'connected':True,'database':'warehouse'}
        def fetch(self,sql,limit):
            calls.append(sql)
            if 'CONNECTIONPROPERTY' in sql:return [{'local_net_address':'TEST-ENDPOINT'}]
            if 'COUNT_BIG' in sql:return [{'exact_query_rows':'1'}]
            return [{'stamp':'12026-11-12T12:34:56.123'}]
        def close(self):calls.append('closed')
    monkeypatch.setattr(b,'make_transport',lambda *args:Transport())
    measures=[]
    def measure(*args):
        measures.append(len(calls));return {'observed':'synthetic'}
    monkeypatch.setattr(b,'measure_native_context',measure)
    receipt=b.execute(request,config)
    evidence=receipt['measured_native_context']
    assert len(measures)==2 and measures[0]<measures[1]
    assert evidence['clock_context']==clock and evidence['cpt_sha256']==b.sha(path)
    assert evidence['company_database_modified'] is False
    assert evidence['started_at']<=evidence['finished_at']
    assert receipt['views']['v']['rows']==[['2026-11-12T12:34:56.123000']]
    assert 'GETDATE()' not in receipt['execution_provenance']['v']['bound_query']
    assert '2026-11-12T12:34:56.123' in receipt['execution_provenance']['v']['bound_query']
    assert calls[-1]=='closed'
