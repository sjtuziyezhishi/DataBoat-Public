"""Optional feedback transport availability cannot suppress valid CPT delivery."""
import hashlib,importlib.util,json,subprocess,sys
from pathlib import Path
from unittest.mock import patch
import pytest
from report_agent.migration.generation_job import generate_report

spec=importlib.util.spec_from_file_location('transport_feedback_fixture',Path(__file__).with_name('test_generation_evidence_feedback_integration.py'))
f=importlib.util.module_from_spec(spec);sys.modules[spec.name]=f;spec.loader.exec_module(f);job=f.job


def configure(root,data=None,static=False):
 p=root/'job.json';j=json.loads(p.read_text());j['evidence_feedback']['transport_config']='transport.json'
 if data is not None:(root/'transport.json').write_bytes(data)
 if static:
  raw=b'<WorkBook><TableDataMap/><Report name="Original"/></WorkBook>';(root/'source.cpt').write_bytes(raw);j['source_sha256']=hashlib.sha256(raw).hexdigest()
 p.write_text(json.dumps(j));return p


def valid():return json.dumps({'base_url':'http://127.0.0.1:8899/decision','connection_name':'SOURCE','database':'fixture','credentials_file':'never-open-private.json'}).encode()


@pytest.mark.parametrize('data',[None,b'not json',b'[]',b'{}',b'{"base_url":42}'])
def test_unavailable_transport_keeps_valid_initial_sql_template_and_precise_pending(job,data):
 root,_=job;p=configure(root,data)
 with patch('report_agent.migration.generation_job.CodexExecClient',return_value=f.Client()),patch('report_agent.migration.generation_job.CodexVariantFactory') as factory,patch('report_agent.evaluation.catalog_batch._transport') as transport:
  factory.return_value.build.return_value.run.return_value=f.result('SELECT TOP 10 code AS code FROM dbo.new_items',7)
  result=generate_report(p,live=True)
 transport.assert_not_called();assert factory.call_count==1
 assert b'dbo.new_items' in Path(result['delivery_file']).read_bytes()
 assert result['report_delivered'] and result['generation_tokens']==7 and not result['evidence_feedback_enabled']
 assert not result['all_business_data_implemented'] and not result['human_approved']
 assert any(t['kind']=='feedback_transport_unavailable' and t['owner']=='framework_manager' and t['requires_company_answer'] is False for t in result['technical_tasks'])
 controls=json.loads((root/'run/checkpoint.json').read_text())['controls'];pin=controls['metadata_input_fingerprints']['feedback_transport_config']
 assert pin['available'] is False and pin['observed_sha256']==(hashlib.sha256(data).hexdigest() if data is not None else None)


def test_unreadable_transport_metadata_is_pending_without_secret_exception_text(job,monkeypatch):
 root,_=job;p=configure(root,static=True)
 import report_agent.migration.generation_job as module
 original=module._metadata_snapshot
 def denied(path,*a,**kw):
  if Path(path).name=='transport.json':raise PermissionError('SYNTHETIC-private-error-message')
  return original(path,*a,**kw)
 monkeypatch.setattr(module,'_metadata_snapshot',denied)
 result=generate_report(p,live=True)
 assert result['report_delivered'] and not result['codex_invoked']
 assert 'SYNTHETIC-private-error-message' not in json.dumps(result)


def test_public_static_cli_missing_transport_delivers_exact_original(job):
 root,_=job;p=configure(root,static=True)
 result=subprocess.run([sys.executable,'scripts/generate_report.py','--job',str(p),'--live'],capture_output=True,text=True)
 assert result.returncode==0,result.stderr
 receipt=json.loads(result.stdout);assert Path(receipt['delivery_file']).read_bytes()==(root/'source.cpt').read_bytes()
 assert receipt['codex_invoked'] is False


@pytest.mark.parametrize('initial',[None,b'not json'])
def test_transport_absence_and_bytes_are_resume_bound(job,initial):
 root,_=job;p=configure(root,initial,static=True);first=generate_report(p,live=True)
 with patch('report_agent.migration.generation_job.CodexExecClient') as model:
  assert generate_report(p,live=True,resume=True)==first
 model.assert_not_called()
 (root/'transport.json').write_bytes(valid())
 with pytest.raises(ValueError):generate_report(p,live=True,resume=True)
 assert Path(first['delivery_file']).exists()


def test_unsafe_transport_origin_not_downgraded_to_missing_metadata(job):
 root,_=job;data=json.loads(valid());data['base_url']='https://example.org/decision';p=configure(root,json.dumps(data).encode())
 with patch('report_agent.migration.generation_job.CodexExecClient') as model:
  with pytest.raises(ValueError,match='loopback'):generate_report(p,live=True)
 model.assert_not_called();assert not list((root/'run').glob('**/*.cpt'))


def test_transport_hash_change_before_open_is_a_hard_conflict(job,monkeypatch):
 root,_=job;p=configure(root,valid());import report_agent.migration.generation_job as module
 original=module._metadata_snapshot;count=0
 def changed(path,*a,**kw):
  nonlocal count
  value=original(path,*a,**kw)
  if Path(path).name=='transport.json':
   count+=1
   if count>1:return value+b' '
  return value
 monkeypatch.setattr(module,'_metadata_snapshot',changed)
 with patch('report_agent.migration.generation_job.CodexExecClient',return_value=f.Client()),patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
  factory.return_value.build.return_value.run.return_value=f.result('SELECT TOP 10 code AS code FROM dbo.new_items',7)
  with pytest.raises(ValueError,match='configuration changed'):generate_report(p,live=True)
 factory.assert_not_called()


def test_owned_transport_loader_uses_snapshot_and_detects_original_change(job):
 root,_=job;p=configure(root,valid());seen=[]
 class Owned:
  def preflight(self):pass
  def close(self):seen.append('closed')
 def loader(snapshot):
  assert Path(snapshot).resolve()!=(root/'transport.json').resolve()
  value=json.loads(Path(snapshot).read_text());assert Path(value['credentials_file']).is_absolute()
  (root/'transport.json').write_bytes(valid()+b' ');return Owned()
 with patch('report_agent.evaluation.catalog_batch._transport',side_effect=loader),patch('report_agent.migration.generation_job.CodexExecClient') as model:
  with pytest.raises(ValueError,match='configuration changed'):generate_report(p,live=True)
 model.assert_not_called();assert seen==['closed']


def test_private_transport_identity_conflict_is_not_availability(job):
 root,_=job;p=configure(root,valid())
 class Owned:
  def preflight(self):raise ValueError('FineReport connected database does not match the configured target')
  def close(self):pass
 with patch('report_agent.evaluation.catalog_batch._transport',return_value=Owned()),patch('report_agent.migration.generation_job.CodexExecClient') as model:
  with pytest.raises(ValueError,match='database does not match'):generate_report(p,live=True)
 model.assert_not_called()


def test_runtime_transport_unavailable_preserves_initial_valid_sql(job):
 root,_=job;p=configure(root,valid());closed=[]
 class Owned:
  def preflight(self):raise OSError('SYNTHETIC-private-network-detail')
  def close(self):closed.append(True)
 with patch('report_agent.evaluation.catalog_batch._transport',return_value=Owned()),patch('report_agent.migration.generation_job.CodexExecClient',return_value=f.Client()),patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
  factory.return_value.build.return_value.run.return_value=f.result('SELECT TOP 10 code AS code FROM dbo.new_items',7)
  result=generate_report(p,live=True)
 assert closed==[True] and result['report_delivered'] and not result['evidence_feedback_enabled']
 assert b'dbo.new_items' in Path(result['delivery_file']).read_bytes() and 'SYNTHETIC-private-network-detail' not in json.dumps(result)


def test_inline_transport_credential_and_unsafe_name_are_hard(job):
 root,_=job;config=json.loads(valid());config['password']='SYNTHETIC-never-model';p=configure(root,json.dumps(config).encode())
 with pytest.raises(ValueError,match='Inline'):generate_report(p,live=True)
 config.pop('password');config['connection_name']='bad;EXEC';(root/'transport.json').write_text(json.dumps(config))
 with pytest.raises(ValueError,match='registered connection'):generate_report(p,live=True)


@pytest.mark.parametrize('key',['password','token','refresh_token','connection_string','credentials'])
def test_parsed_inline_credentials_are_hard_even_when_other_config_fields_missing(job,key):
 root,_=job;p=configure(root,json.dumps({key:'PUBLIC-SYNTHETIC-DO-NOT-MODEL'}).encode())
 with patch('report_agent.migration.generation_job.CodexExecClient') as model:
  with pytest.raises(ValueError,match='Inline'):generate_report(p,live=True)
 model.assert_not_called()


def test_terminal_runtime_transport_failure_resumes_file_only_with_frozen_controls(job):
 root,_=job;p=configure(root,valid())
 class Owned:
  def preflight(self):raise OSError('synthetic unavailable')
  def close(self):pass
 with patch('report_agent.evaluation.catalog_batch._transport',return_value=Owned()),patch('report_agent.migration.generation_job.CodexExecClient',return_value=f.Client()),patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
  factory.return_value.build.return_value.run.return_value=f.result('SELECT TOP 10 code AS code FROM dbo.new_items',7)
  first=generate_report(p,live=True)
 with patch('report_agent.evaluation.catalog_batch._transport') as transport,patch('report_agent.migration.generation_job.CodexExecClient') as model:
  assert generate_report(p,live=True,resume=True)==first
 transport.assert_not_called();model.assert_not_called()


@pytest.mark.parametrize('config',[{'PASSWORD':'PUBLIC-SYNTHETIC'}, {'base_url':'https://example.org/decision'}, {'connection_name':'SOURCE;DELETE'}])
def test_explicit_partial_config_security_conflict_precedes_other_missing_fields(job,config):
 root,_=job;p=configure(root,json.dumps(config).encode())
 with patch('report_agent.migration.generation_job.CodexExecClient') as model:
  with pytest.raises(ValueError):generate_report(p,live=True)
 model.assert_not_called()
