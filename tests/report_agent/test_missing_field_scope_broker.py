"""Missing outputs require all frozen query interfaces, never a name match."""
import hashlib
import pytest
from report_agent.evaluation import registered_broker as b


def setup(tmp_path, candidate_alias='unrelated'):
    def workbook(filename,datasets):
        p=tmp_path/filename
        p.write_text('<WorkBook><TableDataMap>'+''.join('<TableData name="'+name+'"><Connection><DatabaseName>test</DatabaseName></Connection><Query>'+query+'</Query></TableData>' for name,query in datasets)+'</TableDataMap></WorkBook>')
        return p
    refquery='SELECT value AS required FROM dbo.items'
    ref=workbook('reference.cpt',[('ds2',refquery)])
    candidate=workbook('candidate.cpt',[('ds1','SELECT TOP (2) value AS other FROM dbo.items'),('ds2','SELECT TOP (2) value AS '+candidate_alias+' FROM dbo.items')])
    spec={'id':'ds2','reference_scope':'missing_reference_fields','reference_dataset':'ds2','candidate_dataset':None,'ordered':False,'candidate_absence_reason':'All actual frozen candidate interfaces independently gated'}
    resource={'database':'warehouse','schema':'dbo','table':'items','source_sha256':'a'*64,'provenance':'synthetic','columns':[{'name':'value','type':'nvarchar','ordinal_position':1}]}
    runtime={'registry_resources':[resource],'transport_config':{'database':'warehouse'},'dataset_connections':{'reference':{'test':'warehouse'},'candidate':{'test':'warehouse'}}}
    config={'view_contracts':[spec],'reference_cpt_sha256':b.sha(ref),'resources':{'ds2':{'query_sha256':hashlib.sha256(refquery.encode()).hexdigest()}},'runtime':runtime}
    req={'artifact_role':'candidate','views':[spec],'cpt':str(candidate),'cpt_sha256':b.sha(candidate),'reference_cpt':str(ref),'max_rows':2,'context':{'target_id':'synthetic','data_version':'test','parameters':{}}}
    return config,req


def test_broker_proves_same_name_dataset_has_none_of_required_fields(tmp_path,monkeypatch):
    cfg,req=setup(tmp_path)
    def forbidden(*a,**kw):raise AssertionError('No company data query allowed for interface-only proof')
    monkeypatch.setattr(b,'make_transport',forbidden)
    packet=b.execute(req,cfg)
    assert packet['views']=={} and packet['query_executed'] is False
    proof=packet['scope_absence_certification']
    assert proof['candidate_field_absence_verified'] and len(proof['candidate_output_inventory'])==2
    assert proof['missing_reference_fields']==['required']
    assert proof['candidate_cpt_sha256']==req['cpt_sha256']


@pytest.mark.parametrize('alias',['required','REQUIRED'])
def test_any_candidate_field_presence_refuses_absence_even_other_semantics(tmp_path,alias):
    cfg,req=setup(tmp_path,candidate_alias=alias)
    with pytest.raises(ValueError,match='exists in candidate'):
        b.execute(req,cfg)


def test_unknown_candidate_query_cannot_be_ignored_to_prove_absence(tmp_path):
    cfg,req=setup(tmp_path,candidate_alias='unrelated FROM dbo.unknown --')
    with pytest.raises(ValueError):b.execute(req,cfg)


def test_field_absence_rechecks_artifact_pin(tmp_path):
    cfg,req=setup(tmp_path)
    req['cpt_sha256']='b'*64
    with pytest.raises(ValueError,match='fingerprint'):b.execute(req,cfg)
