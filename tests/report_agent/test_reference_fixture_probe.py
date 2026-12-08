import hashlib
import json
from pathlib import Path
import pytest
from report_agent.evaluation import reference_fixture_probe as probe


def save(path, value):
    raw=value.encode() if isinstance(value,str) else json.dumps(value).encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def fixture(tmp_path,monkeypatch):
    identity={'database':'source','profile_id':'reader','identity_mode':'strict_reader'}
    capture={'database':'source','schema':'dbo','tables':['items'],'capture_sha256':'a'*64,
             'rows':[{'TABLE_NAME':'items','COLUMN_NAME':'id','DATA_TYPE':'int','ORDINAL_POSITION':1}],
             'identity':identity}
    monkeypatch.setattr(probe,'_capture',lambda *a:capture)
    sql='SELECT TOP (1) COUNT_BIG(*) AS n FROM dbo.items'
    queryhash=hashlib.sha256(b'SELECT original').hexdigest()
    cpt='<WorkBook><TableDataMap><TableData name="d"><Query>SELECT original</Query></TableData></TableDataMap></WorkBook>'
    cpthash=save(tmp_path/'source.cpt',cpt)
    runtime={'transport_kind':'registered_native_odbc','expected_address':'192.0.2.1','transport_config':{'database':'source'}}
    runtimehash=save(tmp_path/'runtime.json',runtime)
    sqlhash=save(tmp_path/'probe.sql',sql)
    job={'schema_version':1,'purpose':'evaluator_reference_fixture_discovery','source_cpt_file':'source.cpt',
         'source_cpt_sha256':cpthash,'dataset':'d','source_query_sha256':queryhash,'runtime_file':'runtime.json',
         'runtime_sha256':runtimehash,'native_capture_file':'capture.json','native_capture_sha256':'a'*64,
         'queries':[{'id':'domain','transport':'native','sql_file':'probe.sql','sql_sha256':sqlhash,
                     'max_rows':1,'evidence_kind':'aggregate_observation','domain_scope':'Original source eligibility'}]}
    save(tmp_path/'job.json',job)
    class Transport:
        closed=False
        def __init__(self):self.calls=[]
        def preflight(self):return identity
        def fetch(self,sql,limit):
            self.calls.append((sql,limit))
            if 'CONNECTIONPROPERTY' in sql:return [{'local_net_address':'192.0.2.1'}]
            return [{'n':12}]
        def close(self):self.closed=True
    transport=Transport()
    monkeypatch.setattr(probe,'RegisteredNativeReadonlyTransport',lambda *a,**kw:transport)
    return job,transport


def test_pinned_source_only_aggregate_observation_is_never_score(tmp_path,monkeypatch):
    job,t=fixture(tmp_path,monkeypatch)
    result=probe.probe_reference_fixtures(tmp_path/'job.json',tmp_path/'out')
    assert result['queries'][0]['rows']==[{'n':12}]
    assert result['queries'][0]['aggregate_relation_has_no_nested_transfer_limit'] is True
    assert result['queries'][0]['complete_result_or_domain_certified'] is False
    assert result['comparison_authorized'] is False and result['score'] is None
    assert result['candidate_inputs_read'] is False and t.closed
    assert len(t.calls)==2


@pytest.mark.parametrize('alter',[lambda j:j.update(candidate_cpt='private-gold'),
    lambda j:j.update(source_query_sha256='0'*64),
    lambda j:j['queries'][0].update(sql_sha256='0'*64),
    lambda j:j['queries'][0].update(max_rows=2001)])
def test_invalid_pin_or_candidate_surface_rejected_before_transport(tmp_path,monkeypatch,alter):
    job,t=fixture(tmp_path,monkeypatch);alter(job);save(tmp_path/'job.json',job)
    with pytest.raises(ValueError):probe.probe_reference_fixtures(tmp_path/'job.json',tmp_path/'out')
    assert t.calls==[]


@pytest.mark.parametrize('sql',[
    'SELECT TOP (1) COUNT(*) AS n FROM (SELECT TOP (10) id FROM dbo.items) AS x',
    'SELECT TOP (1) id FROM dbo.items',
    'SELECT TOP (1) COUNT(*) AS n FROM dbo.items GROUP BY id'])
def test_aggregate_cannot_hide_bounded_prefix_or_grouped_sample(sql):
    with pytest.raises(ValueError):probe._query_kind(sql,'aggregate_observation',1)


def test_endpoint_failure_preserves_failure_and_closes(tmp_path,monkeypatch):
    job,t=fixture(tmp_path,monkeypatch)
    t.fetch=lambda *a:[{'local_net_address':'192.0.2.2'}]
    with pytest.raises(ValueError,match='endpoint'):probe.probe_reference_fixtures(tmp_path/'job.json',tmp_path/'out')
    assert t.closed
    assert json.loads((tmp_path/'out/failure.json').read_text())['comparison_authorized'] is False
    assert not (tmp_path/'out/receipt.json').exists()


def test_original_linked_uses_fixed_capture_and_fresh_route_adapter(tmp_path,monkeypatch):
    job,t=fixture(tmp_path,monkeypatch)
    job['queries'][0].update(transport='original_linked',linked_capture_file='linked.json',
                            linked_capture_sha256='b'*64,server='fixed',database='erp')
    save(tmp_path/'job.json',job)
    class Linked:
        def __init__(self,transport,**kwargs):
            assert transport is t and kwargs['server']=='fixed'
            self.last_receipt={'sql_rewritten':False,'fresh_route_verified':True}
        def fetch(self,sql,limit):return [{'n':5}]
    monkeypatch.setattr(probe,'OriginalLinkedSnapshotSource',Linked)
    r=probe.probe_reference_fixtures(tmp_path/'job.json',tmp_path/'out')
    assert r['queries'][0]['rows']==[{'n':5}]
    assert r['queries'][0]['original_linked_receipt']['sql_rewritten'] is False


def test_source_cpt_changed_is_rejected_before_connection(tmp_path,monkeypatch):
    job,t=fixture(tmp_path,monkeypatch)
    (tmp_path/'source.cpt').write_text('<changed/>')
    with pytest.raises(ValueError,match='fingerprint'):
        probe.probe_reference_fixtures(tmp_path/'job.json',tmp_path/'out')
    assert t.calls==[]


def test_same_endpoint_different_source_identity_rejected(tmp_path,monkeypatch):
    job,t=fixture(tmp_path,monkeypatch)
    t.preflight=lambda:{'database':'different','profile_id':'reader','identity_mode':'strict_reader'}
    with pytest.raises(ValueError,match='identity'):
        probe.probe_reference_fixtures(tmp_path/'job.json',tmp_path/'out')
    assert t.calls==[] and t.closed


def test_sample_stays_sample_without_domain_completeness_claim(tmp_path,monkeypatch):
    job,t=fixture(tmp_path,monkeypatch)
    job['queries'][0]['evidence_kind']='bounded_sample'
    save(tmp_path/'job.json',job)
    r=probe.probe_reference_fixtures(tmp_path/'job.json',tmp_path/'out')['queries'][0]
    assert r['complete_result_or_domain_certified'] is False
    assert r['aggregate_relation_has_no_nested_transfer_limit'] is False
    assert r['domain_scope_independently_verified'] is False


def test_oversized_query_refused_before_parser():
    with pytest.raises(ValueError,match='Finite'):
        probe._query_kind(' '* (256*1024+1),'bounded_sample',1)
