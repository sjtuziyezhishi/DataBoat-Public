"""Optional source metadata availability reaches formal case delivery handling."""
import json,subprocess,sys
from pathlib import Path
import pytest
from report_agent.evaluation.parallel_catalog import _validate
from report_agent.evaluation.result_job import read,write,digest

AUXILIARY=('source_contracts_file','requirements_file','human_guides_file','feedback_resolution_file')
WORKSPACE=Path(__file__).resolve().parents[2]


def fixture(tmp_path,key):
 source=tmp_path/'source.cpt';source.write_text('<WorkBook><TableDataMap/><ParameterMap><Parameter><Attributes name="original"/></Parameter></ParameterMap><Report name="Original"><Cell value="Keep this page"/></Report></WorkBook>')
 (tmp_path/'transport.json').write_text('{}')
 evaluator=tmp_path/'evaluation.json';evaluator.write_text('EVALUATOR SENTINEL MUST NOT BE OPENED')
 script=tmp_path/'synthetic-frozen/scripts/run_catalog_benchmark.py';script.parent.mkdir(parents=True)
 script.write_text('''import argparse,sys\nfrom pathlib import Path\nfrom unittest.mock import patch\nsys.path.insert(0,'''+repr(str(WORKSPACE))+''')\nfrom report_agent.evaluation.catalog_batch import run_batch\nclass Offline:\n def preflight(self):raise OSError('Synthetic metadata unavailable')\n def close(self):pass\nclass NoModel:\n def __init__(self,config):self.config=config\n def invoke(self,*a,**k):raise AssertionError('Synthetic static template must not invoke a model')\np=argparse.ArgumentParser();p.add_argument('--job');p.add_argument('--phase');a=p.parse_args()\nwith patch('report_agent.migration.generation_job.CodexExecClient',NoModel):\n run_batch(a.job,phase=a.phase,transport_factory=lambda _:Offline())\n''')
 job={'output':str(tmp_path/'output'),'transport_config':'transport.json','max_workers':3,'case_timeout_seconds':30,
  'runtime':{'architecture':'monolithic_c','preparation':'planner_direct','model':'never-invoked','reasoning':'medium','max_rows':2000,'retrieval_budget':40,'table_budget':20,'max_schema_records':5000,'codex_home':str(tmp_path/'unused-auth')},
  'case_runner':{'script':str(script),'sha256':digest(script)},
  'cases':[{'case_id':'synthetic','name':'source only','source_cpt':'source.cpt','source_sha256':digest(source),'evaluation_job':'evaluation.json',key:'missing-source/'+key+'.json'}]}
 path=tmp_path/'job.json';write(path,job);return path,job,source


@pytest.mark.parametrize('key',AUXILIARY)
def test_parallel_validator_anchors_missing_auxiliary_without_opening_evaluator(tmp_path,key,monkeypatch):
 path,job,_=fixture(tmp_path,key);original=Path.open
 def guard(self,*a,**kw):
  if self.resolve()==(tmp_path/'evaluation.json').resolve():pytest.fail('Evaluator content cannot be read before generation barrier')
  return original(self,*a,**kw)
 monkeypatch.setattr(Path,'open',guard)
 normalized,*_=_validate(path)
 assert normalized['cases'][0][key]==str((tmp_path/job['cases'][0][key]).resolve())


@pytest.mark.skipif(not sys.platform.startswith('linux') or not Path('/proc').is_dir(),reason='Real owned process-tree cleanup requires Linux procfs')
@pytest.mark.parametrize('key',AUXILIARY)
def test_public_parallel_cli_missing_auxiliary_still_delivers_full_static_cpt(tmp_path,key):
 path,job,source=fixture(tmp_path,key)
 completed=subprocess.run([sys.executable,str(WORKSPACE/'scripts/run_parallel_catalog_benchmark.py'),'--job',str(path),'--phase','generate'],capture_output=True,text=True,timeout=40)
 assert completed.returncode==0,completed.stderr
 progress=read(Path(job['output'])/'progress.json');assert progress['phase']=='generation_complete'
 case=progress['cases'][0];process=case['generation_process']
 assert process['state']=='complete' and process['alive']is False and process['cleanup_verified']is True
 assert 'evaluation_process' not in case
 child=read(Path(case['output'])/'progress.json')['cases'][0]
 assert Path(child['delivered_file']).read_bytes()==source.read_bytes()
 result=child['generation'];assert result['report_delivered']is True and result['human_approved']is False
 review=read(Path(child['delivered_file']).parent/'pending-review.json')
 tasks=review['technical_tasks'];assert tasks and all(t['owner']=='framework_manager' and t['requires_company_answer']is False for t in tasks)
 if key!='source_contracts_file':
  assert result['outer_failure']['stage']=='generation_configuration' and result['outer_failure']['error_type']=='FileNotFoundError'
  assert result['outer_failure']['requires_company_answer']is False
 assert (tmp_path/'evaluation.json').read_text()=='EVALUATOR SENTINEL MUST NOT BE OPENED'


@pytest.mark.parametrize('bad',['source_sha','source_missing','evaluation_missing','workers','budget','bad_aux_type','empty_aux'])
def test_required_source_evaluator_and_global_guards_remain_fatal(tmp_path,bad):
 path,job,source=fixture(tmp_path,'requirements_file')
 if bad=='source_sha':job['cases'][0]['source_sha256']='0'*64
 if bad=='source_missing':source.unlink()
 if bad=='evaluation_missing':(tmp_path/'evaluation.json').unlink()
 if bad=='workers':job['max_workers']=4
 if bad=='budget':job['runtime']['table_budget']=21
 if bad=='bad_aux_type':job['cases'][0]['requirements_file']={'not':'a path'}
 if bad=='empty_aux':job['cases'][0]['requirements_file']=''
 write(path,job)
 with pytest.raises((ValueError,FileNotFoundError,TypeError)):_validate(path)
 assert not Path(job['output']).exists()


@pytest.mark.skipif(not sys.platform.startswith('linux') or not Path('/proc').is_dir(),reason='Real owned process-tree cleanup requires Linux procfs')
def test_available_source_contract_fingerprint_conflict_is_not_softened(tmp_path):
 path,job,_=fixture(tmp_path,'source_contracts_file')
 contract=tmp_path/'conflicting-source-contract.json'
 write(contract,[{'dataset_name':'not-in-static-source','source_cpt_sha256':'0'*64}])
 job['cases'][0]['source_contracts_file']=str(contract);write(path,job)
 completed=subprocess.run([sys.executable,str(WORKSPACE/'scripts/run_parallel_catalog_benchmark.py'),'--job',str(path),'--phase','generate'],capture_output=True,text=True,timeout=40)
 assert completed.returncode==0,completed.stderr
 progress=read(Path(job['output'])/'progress.json');case=progress['cases'][0]
 child=read(Path(case['output'])/'progress.json')['cases'][0]
 assert child['report_delivered']is False and child['delivery_error_type']=='ValueError'
 assert 'delivered_file' not in child and child['generation_state']=='blocked'
