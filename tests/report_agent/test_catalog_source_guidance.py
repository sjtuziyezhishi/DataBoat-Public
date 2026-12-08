"""Per-case original guidance reaches the shared generator; no evaluator reads."""
import importlib.util,json,hashlib
from pathlib import Path
import pytest
from report_agent.evaluation.catalog_batch import run_batch
from report_agent.evaluation.parallel_catalog import _validate
from report_agent.evaluation.result_job import read,write

spec=importlib.util.spec_from_file_location('catalog_fixture',Path(__file__).with_name('test_catalog_batch.py'))
f=importlib.util.module_from_spec(spec);spec.loader.exec_module(f)


def setup(tmp_path):
 path,job=f.config(tmp_path);job['cases']=job['cases'][:2]
 folder=tmp_path/'source-guidance';folder.mkdir()
 (folder/'requirements.txt').write_text('Original approved source requirement\n保持原业务范围。',encoding='utf8')
 guides=[{'id':'source-approved','report_id':'c0','instruction':'Explicit original business instruction','roles':['monolithic'],'status':'human_guidance','source_refs':['source:approved'],'human_approved':False}]
 write(folder/'guides.json',guides)
 record={'report_id':'c0','source_id':'synthetic','table':'answers','source_record_id':'1','original':{'payload':json.dumps({'reviewer':'offline-reviewer'})}}
 (folder/'archive').mkdir();write(folder/'archive/record.json',record)
 write(folder/'resolution.json',{'report_id':'c0','entries':[{'feedback_ref':'synthetic:answers:1','source':{'path':'archive/record.json','sha256':hashlib.sha256((folder/'archive/record.json').read_bytes()).hexdigest()},'instruction_confirmed':True,'status':'engineering_pending','instruction':'Original source feedback, synthetic offline fixture'}]})
 job['cases'][0].update(requirements_file='source-guidance/requirements.txt',human_guides_file='source-guidance/guides.json',feedback_resolution_file='source-guidance/resolution.json')
 write(path,job);return path,job,folder


def test_catalog_freezes_original_requirement_and_forwards_only_current_case_guidance(tmp_path):
 path,job,folder=setup(tmp_path);seen=[]
 def generate(path,live):
  cfg=read(path);seen.append(cfg);target=path.parent/'delivered.cpt';target.write_bytes(Path(cfg['source_cpt']).read_bytes());return {'state':'synthetic','delivery_file':str(target)}
 run_batch(path,phase='generate',transport_factory=lambda _:f.Offline(),generator=generate)
 assert (folder/'requirements.txt').read_text(encoding='utf8') in Path(seen[0]['requirements_file']).read_text(encoding='utf8')
 assert Path(seen[0]['human_guides_file']).read_bytes()==(folder/'guides.json').read_bytes()
 assert Path(seen[0]['human_guides_file']).parent==tmp_path/'run/c0/source-guidance-inputs'
 assert Path(seen[0]['feedback_resolution_file']).read_bytes()==(folder/'resolution.json').read_bytes()
 assert 'human_guides_file' not in seen[1] and 'feedback_resolution_file' not in seen[1]
 assert 'Original approved source requirement' not in Path(seen[1]['requirements_file']).read_text()
 assert all('evaluation_job' not in cfg for cfg in seen)
 frozen=read(tmp_path/'run/c0/source-guidance.json')
 assert set(frozen)=={'requirements_file','human_guides_file','feedback_resolution_file'}
 assert all({'file','sha256','frozen_file'}<=v.keys() for v in frozen.values())
 from report_agent.review.feedback_workset import load_guides
 assert load_guides(seen[0]['feedback_resolution_file'])[0]['instruction']=='Original source feedback, synthetic offline fixture'
 assert frozen['feedback_resolution_file']['dependencies'][0]['sha256']==hashlib.sha256((folder/'archive/record.json').read_bytes()).hexdigest()


def test_missing_explicit_source_guidance_is_not_silently_ignored_and_outer_delivery_survives(tmp_path):
 path,job,folder=setup(tmp_path);job['cases']=job['cases'][:1];(folder/'requirements.txt').unlink();write(path,job);calls=[]
 result=run_batch(path,phase='generate',transport_factory=lambda _:f.Offline(),generator=lambda *a,**k:calls.append(1))
 assert calls==[];case=result['cases'][0]
 assert case['generation_state']=='blocked' and case['delivered_file']
 assert case['generation']['all_business_data_implemented']is False


def test_parallel_staging_resolves_source_guidance_paths_against_original_job(tmp_path):
 path,job,folder=setup(tmp_path);(tmp_path/'transport.json').write_text('{}')
 for case in job['cases']:
  p=tmp_path/case['evaluation_job'];p.write_text('EVALUATOR CONTENT MUST NOT BE OPENED')
 write(path,job);normalized,*_= _validate(path)
 case=normalized['cases'][0]
 assert case['requirements_file']==str((folder/'requirements.txt').resolve())
 assert case['human_guides_file']==str((folder/'guides.json').resolve())
 assert case['feedback_resolution_file']==str((folder/'resolution.json').resolve())


def test_parallel_missing_source_guidance_is_anchored_for_case_delivery(tmp_path):
 path,job,folder=setup(tmp_path);(tmp_path/'transport.json').write_text('{}')
 for case in job['cases']:(tmp_path/case['evaluation_job']).write_text('DO NOT READ')
 (folder/'guides.json').unlink();write(path,job)
 normalized,*_=_validate(path)
 assert normalized['cases'][0]['human_guides_file']==str((folder/'guides.json').resolve())


def test_frozen_source_guidance_survives_original_file_change_and_direct_loader_validates(tmp_path):
 from report_agent.migration.generation_job import generate_report
 path,job,folder=setup(tmp_path);job['cases']=job['cases'][:1]
 job['runtime'].update(architecture='monolithic_c',preparation='planner_direct',model='not-invoked',reasoning='medium',max_rows=10,retrieval_budget=40,codex_home=str(tmp_path/'unused-auth'))
 write(path,job);seen=[]
 def generator(path,live):
  cfg=read(path)
  write(folder/'guides.json',[{'report_id':'wrong-after-freeze'}])
  preflight=generate_report(path,live=False)
  assert read(cfg['human_guides_file'])[0]['report_id']=='c0'
  seen.append(preflight);return {'state':'preflight-only-synthetic','delivery_file':cfg['source_cpt']}
 result=run_batch(path,phase='generate',transport_factory=lambda _:f.Offline(),generator=generator)
 assert len(seen)==1 and seen[0]['codex_invoked']is False
 assert result['cases'][0]['generation_state']=='preflight-only-synthetic'


@pytest.mark.parametrize('failure',['wrong_report','source_hash'])
def test_existing_guidance_identity_and_archive_hash_checks_remain_active(tmp_path,failure):
 from report_agent.migration.generation_job import generate_report
 path,job,folder=setup(tmp_path);job['cases']=job['cases'][:1]
 job['runtime'].update(architecture='monolithic_c',preparation='planner_direct',model='not-invoked',reasoning='medium',max_rows=10,retrieval_budget=40,codex_home=str(tmp_path/'unused-auth'))
 if failure=='wrong_report':
  guides=read(folder/'guides.json');guides[0]['report_id']='other';write(folder/'guides.json',guides)
 else:(folder/'archive/record.json').write_text('{}')
 write(path,job)
 def generator(path,live):return generate_report(path,live=False)
 result=run_batch(path,phase='generate',transport_factory=lambda _:f.Offline(),generator=generator)
 assert result['cases'][0]['generation_state']=='blocked'
 assert result['cases'][0]['generation']['all_business_data_implemented']is False


def test_evaluator_job_cannot_be_declared_as_source_guidance_or_read_before_barrier(tmp_path,monkeypatch):
 path,job,folder=setup(tmp_path);job['cases']=job['cases'][:1]
 evaluator=tmp_path/'evaluator-private.json';evaluator.write_text('DO NOT READ EVALUATOR CONTENT')
 job['cases'][0].update(evaluation_job=str(evaluator),requirements_file=str(evaluator));write(path,job)
 original=Path.open;reads=[]
 def guarded(self,*args,**kwargs):
  if self.resolve()==evaluator.resolve():reads.append(1);raise AssertionError('Evaluator read before generation barrier')
  return original(self,*args,**kwargs)
 monkeypatch.setattr(Path,'open',guarded)
 result=run_batch(path,phase='generate',transport_factory=lambda _:f.Offline(),generator=lambda *a,**k:pytest.fail('No generation on evaluator-pointer conflict'))
 assert reads==[] and result['cases'][0]['generation_state']=='blocked'
 assert result['cases'][0]['delivered_file']


@pytest.mark.parametrize('alias',['same_path','hardlink','symlink'])
def test_feedback_archive_dependency_cannot_alias_evaluator_job_before_barrier(tmp_path,monkeypatch,alias):
 path,job,folder=setup(tmp_path);job['cases']=job['cases'][:1]
 evaluator=(folder/'archive/record.json').resolve()
 if alias!='same_path':
  alternate=tmp_path/'evaluator-job.json'
  try:
   if alias=='hardlink':alternate.hardlink_to(evaluator)
   else:alternate.symlink_to(evaluator)
  except (OSError,NotImplementedError):pytest.skip('Filesystem alias creation is unavailable')
 else:alternate=evaluator
 job['cases'][0]['evaluation_job']=str(alternate);write(path,job)
 original=Path.open;reads=[]
 def guarded(self,*args,**kwargs):
  if self.resolve()==evaluator:reads.append(1);raise AssertionError('Evaluator dependency read before generation barrier')
  return original(self,*args,**kwargs)
 monkeypatch.setattr(Path,'open',guarded)
 result=run_batch(path,phase='generate',transport_factory=lambda _:f.Offline(),generator=lambda *a,**k:pytest.fail('No generation with evaluator-backed guidance'))
 assert reads==[] and result['cases'][0]['generation_state']=='blocked'
 assert result['cases'][0]['delivered_file']


def test_serial_source_only_generation_retains_legacy_optional_evaluator_job(tmp_path):
 path,job,folder=setup(tmp_path);job['cases']=job['cases'][:1];job['cases'][0].pop('evaluation_job');write(path,job)
 seen=[]
 def generate(path,live):
  cfg=read(path);seen.append(cfg);return {'state':'synthetic-source-only','delivery_file':cfg['source_cpt']}
 result=run_batch(path,phase='generate',transport_factory=lambda _:f.Offline(),generator=generate)
 assert len(seen)==1 and result['cases'][0]['generation_state']=='synthetic-source-only'
