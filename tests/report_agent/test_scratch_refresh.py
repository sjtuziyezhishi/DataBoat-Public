import hashlib
import json
from pathlib import Path

import pytest

from report_agent.evaluation.scratch_refresh import refresh_scratch_inputs
from report_agent.connectors.profiles import DatabaseProfile


def sha(raw): return hashlib.sha256(raw).hexdigest()
def save(path,value):raw=json.dumps(value).encode();path.write_bytes(raw);return sha(raw)


def fixture(tmp_path,monkeypatch,*,unstable=False,too_many=False):
    identity={'connected':True,'database':'source','profile_id':'synthetic','identity_mode':'strict_reader','endpoint':'192.0.2.1'}
    columns=[{'TABLE_NAME':'source','COLUMN_NAME':'id','DATA_TYPE':'int','ORDINAL_POSITION':1,'NUMERIC_PRECISION':10,'NUMERIC_SCALE':0,'IS_NULLABLE':'NO'}]
    capture={'rows':columns,'database':'source','schema':'dbo','tables':['source'],'complete':True,'identity':identity}
    capture['capture_sha256']=sha(json.dumps(capture,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode())
    cp=tmp_path/'capture.json';cp_sha=save(cp,{'state':'measured','capture':capture,'database_modified':False})
    runtime={'transport_kind':'registered_native_odbc','transport_config':{'database':'source','profiles_file':'unused.json','profile_id':'synthetic'},'expected_address':'192.0.2.1'}
    rp=tmp_path/'runtime.json';rp_sha=save(rp,runtime)
    recipe={'schema_version':1,'runtime_file':'runtime.json','runtime_sha256':rp_sha,'captures':{'native':{'kind':'native','file':'capture.json','sha256':cp_sha}},'sources':[{'id':'input','table':'source','capture':'native','source_table':'source','columns':['id'],'max_rows':2000}]}
    recipe_path=tmp_path/'recipe.json';digest=save(recipe_path,recipe)
    class Transport:
        def __init__(self,*a,**kw):self.closed=False;self.queries=[];self.data_calls=0
        def fetch(self,sql,limit):
            self.queries.append(sql)
            if 'COUNT_BIG' in sql:return [{'row_count':2001 if too_many else 1}]
            self.data_calls+=1
            return [{'id':2 if unstable and self.data_calls>1 else 1}]
        def close(self):self.closed=True
    transport=Transport()
    monkeypatch.setattr('report_agent.evaluation.scratch_refresh.RegisteredNativeReadonlyTransport',lambda *a,**kw:transport)
    monkeypatch.setattr('report_agent.evaluation.scratch_refresh.probe_profile_columns',lambda *a,**kw:capture)
    profile=DatabaseProfile('synthetic','synthetic','127.0.0.1',24033,'source',tmp_path/'no-secret.json')
    monkeypatch.setattr('report_agent.evaluation.scratch_refresh.load_profiles',lambda path:[profile])
    context={'state':'measured','identity':identity,'context':{'database_name':'source','endpoint':'192.0.2.1'},'database_modified':False}
    monkeypatch.setattr('report_agent.evaluation.scratch_refresh.probe_source_context',lambda *a,**kw:context)
    monkeypatch.setattr('report_agent.evaluation.scratch_refresh.probe_source_session_options',lambda *a,**kw:context)
    binding={'source_cpt_sha256':'a'*64,'source_query_sha256':'b'*64,'dataset':'ds'}
    return recipe_path,digest,binding,transport


def test_each_refresh_reexecutes_counts_and_rows_and_preserves_private_manifest(tmp_path,monkeypatch):
    path,digest,binding,t=fixture(tmp_path,monkeypatch)
    result=refresh_scratch_inputs(path,digest,tmp_path/'new',parameters={},source_binding=binding)
    assert len(t.queries)==4
    assert result['snapshots'][0]['row_count']==1
    assert result['snapshots'][0]['stable_multiset_bracket'] is True
    assert result['comparison_authorized'] is False
    assert result['source_data_snapshot_consistency_verified'] is False
    assert t.closed
    packet=json.loads(Path(result['snapshots'][0]['file']).read_text())
    assert packet['rows']==[[1]] and packet['context']['source_binding']==binding
    assert packet['complete'] is True and packet['truncated'] is False


@pytest.mark.parametrize('kwargs',[{'unstable':True},{'too_many':True}])
def test_unstable_or_oversized_inputs_fail_without_partial_success(tmp_path,monkeypatch,kwargs):
    path,digest,binding,t=fixture(tmp_path,monkeypatch,**kwargs)
    with pytest.raises(ValueError):refresh_scratch_inputs(path,digest,tmp_path/'new',parameters={},source_binding=binding)
    failure=json.loads((tmp_path/'new/failure.json').read_text())
    assert failure['comparison_authorized'] is False and failure['benchmark_score'] is None
    assert not (tmp_path/'new/manifest.json').exists()
    assert t.closed


def test_recipe_fingerprint_fails_before_transport(tmp_path,monkeypatch):
    path,digest,binding,t=fixture(tmp_path,monkeypatch)
    with pytest.raises(ValueError,match='fingerprint'):
        refresh_scratch_inputs(path,'0'*64,tmp_path/'new',parameters={},source_binding=binding)
    assert t.queries==[] and not (tmp_path/'new').exists()
