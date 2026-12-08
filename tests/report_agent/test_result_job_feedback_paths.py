"""--generate relocation keeps source feedback files anchored to their job."""
import copy,json,sys,types
from pathlib import Path
from unittest.mock import patch
import pytest
from report_agent.evaluation.result_job import run_job,digest,write


@pytest.mark.parametrize('mode',['relative','absolute','missing_optional','disabled'])
def test_relocated_source_job_keeps_nested_feedback_paths_pins_and_isolation(tmp_path,mode):
    source_dir=tmp_path/'source-jobs';source_dir.mkdir();meta=source_dir/'metadata';meta.mkdir()
    raw=b'<WorkBook><TableDataMap><TableData name="x"><Query>SELECT 1 AS n</Query></TableData></TableDataMap></WorkBook>'
    source=source_dir/'source.cpt';source.write_bytes(raw)
    inventory=meta/'inventory.json';inventory.write_text('{"rows":[]}')
    transport=meta/'transport.json';transport.write_text('{"profile_id":"source-alias"}')
    feedback={'enabled':mode!='disabled','max_revisions':2,'max_probes':3,'max_samples':3,'inventory_file':'metadata/inventory.json','inventory_sha256':digest(inventory),'transport_config':'metadata/transport.json'}
    if mode=='absolute':feedback.update(inventory_file=str(inventory),transport_config=str(transport))
    if mode=='missing_optional':inventory.unlink()
    generation={'source_cpt':'source.cpt','output':'unused','evidence_feedback':feedback}
    path=source_dir/'generation.json';write(path,generation);before=path.read_bytes();seen=[]
    context={'target_id':'synthetic','data_version':'fixed','parameters':{}}
    receipt={'cpt_sha256':digest(source),'context':context,'complete':True,'truncated':False,'views':{'v':{'columns':[{'name':'n','type':'integer'}],'rows':[[1]]}}}
    write(tmp_path/'rows.json',receipt)
    job={'case_id':'synthetic','generation_job':str(path),'reference_cpt':str(source),'reference_results':'rows.json','candidate_results':'rows.json','context':context,'views':[{'id':'v'}],'max_rows':10,'private_evaluator_hint':'GOLD_SENTINEL_NOT_SOURCE'}
    write(tmp_path/'job.json',job)
    def fake_generate(relocated,live=False):
        config=json.loads(relocated.read_text());seen.append((live,copy.deepcopy(config)))
        if not live:return {'state':'synthetic_preflight'}
        output=Path(config['output']);output.mkdir();delivery=output/'candidate.cpt';delivery.write_bytes(raw)
        return {'candidate_file':str(delivery),'generation_tokens':0,'report_delivered':True}
    module=types.ModuleType('report_agent.migration.generation_job');module.generate_report=fake_generate
    with patch.dict(sys.modules,{'report_agent.migration.generation_job':module}):result=run_job(tmp_path/'job.json',tmp_path/'run',generate=True,allow_model_input=True)
    assert [live for live,_ in seen]==[False,True] and result['score']==100
    for _,relocated in seen:
        actual=relocated['evidence_feedback']
        assert actual['inventory_file']==str(inventory.resolve()) and actual['transport_config']==str(transport.resolve())
        assert {k:v for k,v in actual.items() if k not in ['inventory_file','transport_config']}=={k:v for k,v in feedback.items() if k not in ['inventory_file','transport_config']}
        assert 'reference_cpt' not in relocated and 'private_evaluator_hint' not in relocated
        assert 'GOLD_SENTINEL_NOT_SOURCE' not in json.dumps(relocated)
        assert json.loads(Path(actual['transport_config']).read_text())['profile_id']=='source-alias'
    assert path.read_bytes()==before


def test_disabled_null_optional_fields_remain_for_source_policy_validation(tmp_path):
    source=tmp_path/'source.cpt';source.write_text('<WorkBook><TableDataMap/></WorkBook>')
    write(tmp_path/'generation.json',{'source_cpt':'source.cpt','evidence_feedback':{'enabled':False,'inventory_file':None,'transport_config':None}})
    write(tmp_path/'job.json',{'case_id':'synthetic','generation_job':'generation.json'})
    seen=[]
    def preflight(path,live=False):seen.append(json.loads(path.read_text()));raise ValueError('Synthetic stop before model')
    module=types.ModuleType('report_agent.migration.generation_job');module.generate_report=preflight
    with patch.dict(sys.modules,{'report_agent.migration.generation_job':module}):result=run_job(tmp_path/'job.json',tmp_path/'run',generate=True,allow_model_input=True)
    assert seen[0]['evidence_feedback']=={'enabled':False,'inventory_file':None,'transport_config':None}
    assert result['model_called']is False
