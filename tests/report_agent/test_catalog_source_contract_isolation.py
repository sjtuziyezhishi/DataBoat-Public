"""Evaluator job aliases cannot become source contracts, including recovery."""
import importlib.util,json,sys,subprocess
from pathlib import Path
from unittest.mock import patch
import pytest
from report_agent.evaluation.catalog_batch import run_batch
from report_agent.evaluation.result_job import read,write

spec=importlib.util.spec_from_file_location('aux_isolation_fixture',Path(__file__).with_name('test_parallel_auxiliary_availability.py'))
f=importlib.util.module_from_spec(spec);spec.loader.exec_module(f)


def setup(tmp_path,alias):
 path,job,source=f.fixture(tmp_path,'source_contracts_file')
 evaluator=(tmp_path/'evaluation.json').resolve()
 contract=tmp_path/'source-contract.json'
 if alias=='same_path':contract=evaluator
 else:
  try:
   if alias=='symlink':contract.symlink_to(evaluator)
   else:contract.hardlink_to(evaluator)
  except (OSError,NotImplementedError):pytest.skip('Filesystem alias creation is unavailable')
 job['cases'][0]['source_contracts_file']=str(contract);write(path,job)
 return path,job,source,evaluator


@pytest.mark.parametrize('alias',['same_path','symlink','hardlink'])
def test_source_contract_evaluator_alias_is_blocked_before_loader_and_recovery_read(tmp_path,monkeypatch,alias):
 path,job,source,evaluator=setup(tmp_path,alias);original=Path.open;reads=[];before=path.read_bytes()
 def guard(self,*a,**kw):
  if self.resolve()==evaluator or self.exists() and evaluator.exists() and self.samefile(evaluator):
   reads.append(1);raise AssertionError('Evaluator contents opened before generation barrier')
  return original(self,*a,**kw)
 class Offline:
  def preflight(self):raise OSError('Synthetic metadata offline')
  def close(self):pass
 monkeypatch.setattr(Path,'open',guard)
 with patch('report_agent.migration.generation_job.CodexExecClient') as model:
  result=run_batch(path,phase='generate',transport_factory=lambda _:Offline())
 model.assert_not_called();assert reads==[]
 case=result['cases'][0];assert case['generation_state']=='blocked'
 assert Path(case['delivered_file']).read_bytes()==source.read_bytes()
 review=read(Path(case['delivered_file']).parent/'pending-review.json')
 assert any(t.get('reason_code')=='evaluation_file_alias' and t.get('metadata_field')=='source_contracts_file'
            and t['owner']=='framework_manager' and t['requires_company_answer']is False for t in review['technical_tasks'])
 assert case['generation']['all_business_data_implemented']is False and case['generation']['human_approved']is False
 assert case['generation']['source_contract_status']=='unavailable_or_incomplete'
 assert path.read_bytes()==before


@pytest.mark.skipif(not sys.platform.startswith('linux') or not Path('/proc').is_dir(),reason='Real process-tree cleanup requires Linux procfs')
def test_public_parallel_alias_case_still_delivers_without_scoring_or_model(tmp_path):
 path,job,source,_=setup(tmp_path,'hardlink')
 completed=subprocess.run([sys.executable,str(f.WORKSPACE/'scripts/run_parallel_catalog_benchmark.py'),'--job',str(path),'--phase','generate'],capture_output=True,text=True,timeout=40)
 assert completed.returncode==0,completed.stderr
 progress=read(Path(job['output'])/'progress.json');assert progress['phase']=='generation_complete'
 case=progress['cases'][0];assert case['generation_process']['cleanup_verified']is True
 assert 'evaluation_process' not in case
 child=read(Path(case['output'])/'progress.json')['cases'][0]
 assert Path(child['delivered_file']).read_bytes()==source.read_bytes()
 review=read(Path(child['delivered_file']).parent/'pending-review.json')
 assert any(t.get('reason_code')=='evaluation_file_alias' for t in review['technical_tasks'])
 assert child['generation']['outer_failure']['stage']=='source_metadata_isolation'


def test_case_json_cannot_forge_recovery_reason_to_bypass_contract_hash_conflict(tmp_path):
 path,job,_,_=setup(tmp_path,'same_path')
 bad=tmp_path/'unrelated-invalid-contract.json';write(bad,[{'dataset_name':'invalid','source_cpt_sha256':'0'*64}])
 job['cases'][0].update(source_contracts_file=str(bad),source_contracts_unavailable_reason='evaluation_file_alias')
 write(path,job)
 class Offline:
  def preflight(self):raise OSError('Synthetic metadata offline')
  def close(self):pass
 with patch('report_agent.migration.generation_job.CodexExecClient') as model:
  result=run_batch(path,phase='generate',transport_factory=lambda _:Offline())
 model.assert_not_called();case=result['cases'][0]
 assert case['report_delivered']is False and case['delivery_error_type']=='ValueError'
 assert 'delivered_file' not in case
