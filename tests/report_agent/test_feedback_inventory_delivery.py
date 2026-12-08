"""Unavailable optional feedback must not suppress original-template delivery."""
import hashlib,json,subprocess,sys
from pathlib import Path
from types import SimpleNamespace as N
from unittest.mock import patch
import importlib.util
import pytest
from report_agent.migration.generation_job import generate_report

spec=importlib.util.spec_from_file_location('feedback_fixture',Path(__file__).with_name('test_generation_evidence_feedback_integration.py'))
f=importlib.util.module_from_spec(spec);sys.modules[spec.name]=f;spec.loader.exec_module(f)
job=f.job

def configure(root, *, static=False, data=None):
 p=root/'job.json';cfg=json.loads(p.read_text())
 if static:
  raw=b'<WorkBook><TableDataMap/><Report name="page"><Cell value="Original static text"/></Report></WorkBook>'
  (root/'source.cpt').write_bytes(raw);cfg['source_sha256']=hashlib.sha256(raw).hexdigest()
 if data is None:(root/'inventory.json').unlink()
 else:
  (root/'inventory.json').write_bytes(data);cfg['evidence_feedback']['inventory_sha256']=hashlib.sha256(data).hexdigest()
 p.write_text(json.dumps(cfg));return p

@pytest.mark.parametrize('data',[None,b'not json',b'{}',b'[]',b'{"rows":[{"TABLE_SCHEMA":"dbo"}]}'])
def test_optional_inventory_unavailable_keeps_initial_valid_sql_and_pending(job,data):
 root,_=job;p=configure(root,data=data)
 with patch('report_agent.migration.generation_job.CodexExecClient',return_value=f.Client()),patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
  factory.return_value.build.return_value.run.return_value=f.result('SELECT TOP 10 code AS code FROM dbo.new_items',7)
  result=generate_report(p,live=True,evidence_transport=f.Transport())
 assert factory.call_count==1 and result['generation_tokens']==7 and result['evidence_revisions']==0
 assert b'dbo.new_items' in Path(result['delivery_file']).read_bytes()
 assert any(t['kind']=='feedback_inventory_unavailable' and t['requires_company_answer']is False for t in result['technical_tasks'])
 assert result['evidence_feedback_enabled']is False and result['all_business_data_implemented']is False
 assert result['human_approved']is False


def test_static_public_cli_delivers_unchanged_without_model_or_inventory(job):
 root,_=job;p=configure(root,static=True)
 completed=subprocess.run([sys.executable,'scripts/generate_report.py','--job',str(p),'--live'],capture_output=True,text=True)
 assert completed.returncode==0,completed.stderr
 result=json.loads(completed.stdout);assert Path(result['delivery_file']).read_bytes()==(root/'source.cpt').read_bytes()
 assert result['model_attempted']is False and result['codex_invoked']is False
 assert result['technical_tasks'] and result['report_delivered']


def test_missing_inventory_resume_is_file_only_and_replacement_rejected(job):
 root,inventory=job;p=configure(root,static=True)
 first=generate_report(p,live=True)
 with patch('report_agent.migration.generation_job.CodexExecClient') as client:
  assert generate_report(p,live=True,resume=True)==first
 client.assert_not_called()
 # A formerly unavailable inventory cannot silently become a new input on resume.
 (root/'inventory.json').write_text(json.dumps({'rows':inventory}))
 with pytest.raises(ValueError):generate_report(p,live=True,resume=True)
 assert Path(first['delivery_file']).exists()


def test_unreadable_inventory_is_pending_but_existing_hash_conflict_is_fatal(job,monkeypatch):
 root,_=job;p=root/'job.json'
 from report_agent.migration import generation_job as g
 original=g._metadata_snapshot
 def blocked(path,*args,**kwargs):
  if Path(path).name=='inventory.json':raise PermissionError('synthetic private message')
  return original(path,*args,**kwargs)
 monkeypatch.setattr(g,'_metadata_snapshot',blocked)
 result=generate_report(p)
 assert any(t['kind']=='feedback_inventory_unavailable' for t in result['technical_tasks'])
 assert 'private message' not in json.dumps(result)
 monkeypatch.setattr(g,'_metadata_snapshot',original)
 (root/'inventory.json').write_text('{}')
 with pytest.raises(ValueError,match='fingerprint'):generate_report(p,live=True)


@pytest.mark.parametrize('change',[{'max_rows':0},{'retrieval_budget':41},{'table_budget':21},{'max_schema_records':5001},{'preparation':'invalid'},{'source_sha256':'0'*64}])
def test_optional_inventory_does_not_relax_source_or_budget_contract(job,change):
 root,_=job;p=configure(root);cfg=json.loads(p.read_text());cfg.update(change);p.write_text(json.dumps(cfg))
 with pytest.raises(ValueError):generate_report(p,live=True)
 assert not list((root/'run').glob('**/*.cpt'))


def test_missing_inventory_and_initial_evidence_still_deliver_complete_source_template(job):
 root,inventory=job;p=configure(root);(root/'evidence.json').unlink()
 original=(root/'source.cpt').read_bytes()
 with patch('report_agent.migration.generation_job.CodexExecClient',return_value=f.Client()),patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
  result=generate_report(p,live=True,evidence_transport=f.Transport(),evidence_inventory=inventory)
 factory.assert_not_called()
 delivered=Path(result['delivery_file']).read_bytes()
 assert b'<Report name="page"' in delivered and result['report_delivered']is True
 assert {t['kind'] for t in result['technical_tasks']} >= {'feedback_inventory_unavailable','evidence_index_unavailable'}
 assert result['generation_tokens']==0 and result['evidence_feedback_enabled']is False
 assert (root/'source.cpt').read_bytes()==original


def test_matched_but_malformed_inventory_replacement_cannot_resume(job):
 root,_=job;p=configure(root,static=True,data=b'not json')
 receipt=generate_report(p,live=True)
 (root/'inventory.json').write_text('{}')
 with pytest.raises(ValueError,match='fingerprint'):generate_report(p,live=True,resume=True)
 assert Path(receipt['delivery_file']).exists()
