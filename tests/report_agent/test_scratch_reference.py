import hashlib,json
from pathlib import Path
from types import SimpleNamespace
import pytest
from report_agent.evaluation import scratch_reference as s
from report_agent.evaluation import registered_broker as b
from report_agent.evaluation.result_equivalence import compare_receipts
from report_agent.evaluation.field_accuracy import compare_fields


def fixture(tmp_path):
    query='DECLARE @x int; SET @x=1; SELECT @x AS value;'
    cpt=tmp_path/'reference.cpt';cpt.write_text('<WorkBook><TableDataMap><TableData name="ds"><Connection><DatabaseName>source</DatabaseName></Connection><Query>'+query+'</Query></TableData></TableDataMap></WorkBook>')
    sha=hashlib.sha256(cpt.read_bytes()).hexdigest();artifacts=tmp_path/'artifacts';artifacts.mkdir()
    job={'source_cpt':str(cpt),'source_sha256':sha,'dataset':'ds','parameters':{},'snapshots':[],
         'object_bindings':{},'source_context_file':'context.json','source_context_sha256':'c'*64,
         'scratch_instance':{'host':'127.0.0.1','port':15439,'autostart':False,'admin_credentials_file':'NEVER_READ.json'},
         'output':'old-output','max_rows':10,'timeout_seconds':10}
    filename=tmp_path/'template.json';filename.write_text(json.dumps(job))
    record={'policy':'diagnostic_replay_unscorable','job_file':str(filename),
            'job_sha256':hashlib.sha256(filename.read_bytes()).hexdigest(),'artifact_root':str(artifacts)}
    request={'artifact_role':'reference','cpt':str(cpt),'cpt_sha256':sha,'context':{'target_id':'synthetic','data_version':'synthetic','parameters':{}},
             'max_rows':10,'views':[{'id':'v','reference_dataset':'ds','candidate_dataset':'ds','ordered':False}]}
    return query,job,record,request


def mock_replay(monkeypatch, *, outputs=None, mutate=None, exit_code=0):
    calls=[]
    def run(command,**kwargs):
        calls.append(command)
        assert command[-1]=='--live' and Path(command[1]).name=='replay_scratch_program.py'
        assert kwargs['shell'] is False and kwargs['check'] is False
        actual=Path(command[3]);job=json.loads(actual.read_text());out=Path(job['output']);out.mkdir()
        if exit_code:
            (out/'failure.json').write_text('{"state":"scratch_replay_failed"}')
            return SimpleNamespace(returncode=exit_code)
        output={'columns':['value'],'native_column_metadata':[{'name':'value','python_type':'builtins.int','scale':0}],
                'rows':[[1]],'complete':True,'truncated':False,'exact_row_count':1}
        native={'job_sha256':hashlib.sha256(actual.read_bytes()).hexdigest(),'source_cpt_sha256':job['source_sha256'],
                'source_sha256':hashlib.sha256(b.parse_finereport_xml(Path(job['source_cpt']).read_bytes()).findtext('./TableDataMap/TableData/Query').strip().encode()).hexdigest(),
                'dataset':job['dataset'],'source_context_sha256':job['source_context_sha256'],'scratch_job_cleaned':True,
                'company_program_executed':False,'source_equivalence_verified':False,'outputs':[output] if outputs is None else outputs}
        if mutate:mutate(native)
        (out/'result.json').write_text(json.dumps(native))
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(s.subprocess,'run',run)
    return calls


def test_each_reference_role_runs_fresh_and_never_imports_old_result(tmp_path,monkeypatch):
    query,job,record,request=fixture(tmp_path);calls=mock_replay(monkeypatch)
    receipts=[]
    for role in ['reference','reference_after']:
        receipts.append(s.execute_scratch_reference(record,{**request,'artifact_role':role},dataset='ds',raw_query=query))
    assert len(calls)==2 and calls[0][3]!=calls[1][3]
    assert json.loads(Path(record['job_file']).read_text())==job
    assert not (tmp_path/'NEVER_READ.json').exists()
    for receipt in receipts:
        assert receipt['views']['v']['rows']==[[1]]
        assert receipt['complete'] is True and receipt['truncated'] is False
        assert receipt['comparison_authorized'] is False and receipt['source_equivalence_verified'] is False
        evidence=receipt['execution_provenance']['v']['scratch_reference_replay']
        assert Path(evidence['native_result_file']).exists() and evidence['actual_outputs'][0]['complete'] is True


@pytest.mark.parametrize('change',[
 {'artifact_role':'candidate'},{'context':{'parameters':{'different':'x'}}},{'max_rows':1.5},
])
def test_invalid_binding_rejected_without_execution(tmp_path,monkeypatch,change):
    query,_,record,request=fixture(tmp_path);calls=mock_replay(monkeypatch)
    with pytest.raises(ValueError):s.execute_scratch_reference(record,{**request,**change},dataset='ds',raw_query=query)
    assert calls==[]


def test_wrong_query_job_fingerprint_and_policy_cannot_replay(tmp_path,monkeypatch):
    query,_,record,request=fixture(tmp_path);calls=mock_replay(monkeypatch)
    for bad,raw in [({**record,'job_sha256':'0'*64},query),(record,'SELECT 99 AS changed'),({**record,'policy':'allow_old_snapshots_to_score'},query)]:
        with pytest.raises(ValueError):s.execute_scratch_reference(bad,request,dataset='ds',raw_query=raw)
    assert calls==[]


@pytest.mark.parametrize('mode',['no_output','float_output','bad_binding','replay_failure'])
def test_unsupported_or_failed_actual_run_retains_evidence_without_fake_receipt(tmp_path,monkeypatch,mode):
    query,_,record,request=fixture(tmp_path)
    options={'outputs':[]} if mode=='no_output' else {'mutate':lambda p:p['outputs'][0]['native_column_metadata'][0].update(python_type='builtins.float')} if mode=='float_output' else {'mutate':lambda p:p.update(job_sha256='0'*64)} if mode=='bad_binding' else {'exit_code':1}
    calls=mock_replay(monkeypatch,**options)
    with pytest.raises(s.ScratchReferenceUnavailable) as failure:
        s.execute_scratch_reference(record,request,dataset='ds',raw_query=query)
    assert len(calls)==1 and 'attempt_directory' in failure.value.evidence
    blocked=b.blocked_receipt(request,failure.value)
    assert blocked['complete'] is False and 'views' not in blocked and 'scratch_reference_replay' in blocked


def test_native_exact_types_and_rejected_datetime_precision():
    descriptors=[('t','builtins.str',None),('n','decimal.Decimal',2),('b','builtins.bytes',None),('d','datetime.date',0)]
    output={'columns':[x[0] for x in descriptors], 'native_column_metadata':[{'name':n,'python_type':p,'scale':scale} for n,p,scale in descriptors],
        'rows':[['中文 ',{'physical_python_type':'decimal','exact':'123.40'},{'physical_python_type':'bytes','hex':'00FF'},{'physical_python_type':'date','iso':'2026-11-12'}],
                [None,None,None,None]],'complete':True,'truncated':False,'exact_row_count':2}
    result=s._typed_output(output,10)
    assert result['rows']==[['中文 ','123.40','00FF','2026-11-12'],[None,None,None,None]]
    output['native_column_metadata'][0].update(python_type='datetime.datetime',scale=7)
    with pytest.raises(ValueError,match='lossy'):s._typed_output(output,10)


@pytest.mark.parametrize('denied_role',['reference','candidate'])
def test_both_comparators_forbid_numeric_scores_even_for_identical_imported_values(denied_role):
    context={'target_id':'synthetic','data_version':'synthetic','parameters':{}}
    packet={'cpt_sha256':'a','context':context,'complete':True,'truncated':False,
            'views':{'v':{'columns':[{'name':'x','type':'integer'}],'rows':[[1]]}}}
    a=dict(packet);c=dict(packet)
    (a if denied_role=='reference' else c)['comparison_authorized']=False
    args={'reference_sha':'a','candidate_sha':'a','context':context,'views':[{'id':'v'}]}
    assert compare_receipts(a,c,**args)['score'] is None
    fields=compare_fields(a,c,**args)
    assert fields['field_accuracy'] is fields['observed_field_accuracy'] is fields['cell_accuracy'] is None
    assert fields['reason']=='comparison_not_authorized'


def test_broker_adapter_is_reference_only_and_preserves_raw_hash_gate(tmp_path,monkeypatch):
    query,_,record,request=fixture(tmp_path)
    cpt=Path(request['cpt']);cpt.write_text(cpt.read_text().replace(query,'SELECT 1 AS value'))
    request['cpt_sha256']=hashlib.sha256(cpt.read_bytes()).hexdigest()
    spec=request['views'][0]
    config={'view_contracts':[spec],'reference_cpt_sha256':request['cpt_sha256'],
        'resources':{'v':{'query_sha256':hashlib.sha256(b'SELECT 1 AS value').hexdigest(),'reference_scratch':record}},
        'runtime':{'transport_config':{'database':'warehouse'},'dataset_connections':{'reference':{'source':'warehouse'},'candidate':{'source':'warehouse'}},
                   'registry_resources':[],'expected_address':'TEST'}}
    calls=[]
    def replay(*args,**kwargs):
        calls.append(kwargs)
        return {'execution_provenance':{'v':{}},'comparison_authorized':False}
    monkeypatch.setattr(s,'execute_scratch_reference',replay)
    assert b.execute(request,config)['comparison_authorized'] is False and len(calls)==1
    monkeypatch.setattr(b,'make_transport',lambda *args:(_ for _ in ()).throw(RuntimeError('ordinary candidate transport')))
    with pytest.raises(RuntimeError,match='ordinary candidate transport'):b.execute({**request,'artifact_role':'candidate'},config)
    assert len(calls)==1
    config['resources']['v']['query_sha256']='0'*64
    with pytest.raises(ValueError,match='frozen audited'):b.execute(request,config)
    assert len(calls)==1


def test_unscorable_supported_typed_schema_keeps_denominator_only():
    from report_agent.evaluation.result_job import _reference_denominator
    context={'target_id':'synthetic','data_version':'synthetic','parameters':{}}
    packet={'artifact_role':'reference','cpt_sha256':'a','context':context,'complete':True,'truncated':False,
        'comparison_authorized':False,'views':{'v':{'columns':[{'name':'x','type':'integer'}],'rows':[[1]]}}}
    fields=_reference_denominator(packet,reference_sha='a',context=context,views=[{'id':'v'}],max_rows=10,reason='comparison_not_authorized')
    assert fields['expected_fields']==1 and fields['expected_field_denominator_complete']
    assert fields['evaluated_fields']==fields['correct_fields']==0 and fields['field_accuracy'] is None


def test_refresh_is_called_independently_for_each_reference_and_remains_unscorable(tmp_path,monkeypatch):
    from report_agent.evaluation import scratch_refresh
    query,job,record,request=fixture(tmp_path)
    job['snapshots']=[{'file':'old.json','sha256':'a'*64,'table':'source','max_rows':10}]
    Path(record['job_file']).write_text(json.dumps(job));record['job_sha256']=hashlib.sha256(Path(record['job_file']).read_bytes()).hexdigest()
    recipe=tmp_path/'recipe.json';recipe.write_text('{}');record.update(refresh_recipe_file=str(recipe),refresh_recipe_sha256=hashlib.sha256(recipe.read_bytes()).hexdigest())
    refreshed=[]
    def refresh(recipe_file,recipe_sha,output,*,parameters,source_binding):
        refreshed.append(output);output.mkdir()
        fresh={'state':'fresh_scoped_inputs_captured','recipe_sha256':recipe_sha,'source_binding':source_binding,
               'parameters_sha256':hashlib.sha256(json.dumps(parameters,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest(),
               'database_modified':False,'comparison_authorized':False,
               'source_context_file':str(output/'context.json'),'source_context_sha256':'c'*64,
               'source_options_file':str(output/'options.json'),'source_options_sha256':'d'*64,
               'snapshots':[{'file':str(output/'input.json'),'sha256':'b'*64,'table':'source','max_rows':10}]}
        (output/'manifest.json').write_text(json.dumps(fresh));return fresh
    monkeypatch.setattr(scratch_refresh,'refresh_scratch_inputs',refresh)
    calls=mock_replay(monkeypatch)
    for role in ['reference','reference_after']:
        receipt=s.execute_scratch_reference(record,{**request,'artifact_role':role},dataset='ds',raw_query=query)
        assert receipt['comparison_authorized'] is False
        evidence=receipt['execution_provenance']['v']['scratch_reference_replay']
        assert evidence['snapshot_inputs'][0]['sha256']=='b'*64 and Path(evidence['refresh_manifest_file']).exists()
    assert len(refreshed)==len(calls)==2 and refreshed[0]!=refreshed[1]
    assert all(json.loads(Path(call[3]).read_text())['snapshots'][0]['sha256']=='b'*64 for call in calls)


def test_failed_live_refresh_never_executes_scratch_cli(tmp_path,monkeypatch):
    from report_agent.evaluation import scratch_refresh
    query,_,record,request=fixture(tmp_path);recipe=tmp_path/'recipe.json';recipe.write_text('{}')
    record.update(refresh_recipe_file=str(recipe),refresh_recipe_sha256=hashlib.sha256(recipe.read_bytes()).hexdigest())
    monkeypatch.setattr(scratch_refresh,'refresh_scratch_inputs',lambda *args,**kwargs:(_ for _ in ()).throw(ValueError('incomplete snapshots')))
    calls=mock_replay(monkeypatch)
    with pytest.raises(s.ScratchReferenceUnavailable,match='live input refresh failed'):
        s.execute_scratch_reference(record,request,dataset='ds',raw_query=query)
    assert calls==[]
