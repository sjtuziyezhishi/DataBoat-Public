"""Declared unavailable guidance is a technical pending delivery, never approval."""
import hashlib,importlib.util,json,sys
from pathlib import Path
from unittest.mock import patch
import pytest
from report_agent.migration.generation_job import generate_report

spec=importlib.util.spec_from_file_location('guidance_feedback_fixture',Path(__file__).with_name('test_generation_evidence_feedback_integration.py'))
f=importlib.util.module_from_spec(spec);sys.modules[spec.name]=f;spec.loader.exec_module(f);job=f.job


def configure(root,key,data=None):
 p=root/'job.json';j=json.loads(p.read_text());j[key]='declared-guidance.txt'
 if data is not None:(root/'declared-guidance.txt').write_bytes(data)
 p.write_text(json.dumps(j));return p


@pytest.mark.parametrize('key',['requirements_file','human_guides_file','feedback_resolution_file'])
@pytest.mark.parametrize('data',[None,b'\xffinvalid utf8'])
def test_missing_declared_guidance_delivers_complete_template_without_new_model(job,key,data):
 root,_=job;p=configure(root,key,data);original=(root/'source.cpt').read_bytes()
 with patch('report_agent.migration.generation_job.CodexExecClient') as model,patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
  result=generate_report(p,live=True)
 model.assert_not_called();factory.assert_not_called()
 assert result['report_delivered'] and Path(result['delivery_file']).exists() and not result['candidate_generated']
 assert result['generation_tokens']==0 and not result['model_attempted'] and not result['all_business_data_implemented'] and not result['human_approved']
 assert (root/'source.cpt').read_bytes()==original and b'<Report name="page"' in Path(result['delivery_file']).read_bytes()
 assert any(x['kind']=='source_guidance_unavailable' and x['metadata_field']==key and x['owner']=='framework_manager' and x['requires_company_answer'] is False for x in result['technical_tasks'])
 controls=json.loads((root/'run/checkpoint.json').read_text())['controls'];pin=controls['metadata_input_fingerprints']['source_guidance'][key]
 assert pin['available'] is False and pin['observed_sha256']==(hashlib.sha256(data).hexdigest() if data is not None else None)


@pytest.mark.parametrize('key',['human_guides_file','feedback_resolution_file'])
def test_syntax_invalid_declared_guidance_is_unknown_not_new_model(job,key):
 root,_=job;p=configure(root,key,b'{broken')
 with patch('report_agent.migration.generation_job.CodexExecClient') as model:result=generate_report(p,live=True)
 model.assert_not_called();assert result['report_delivered'] and not result['all_business_data_implemented']


@pytest.mark.parametrize('key,data',[('human_guides_file',b'[ {"report_id":"other"} ]'),('human_guides_file',b'{}'),('feedback_resolution_file',b'{"report_id":"other","entries":[]}')])
def test_parsed_guidance_identity_conflicts_stay_fatal(job,key,data):
 root,_=job;p=configure(root,key,data)
 with patch('report_agent.migration.generation_job.CodexExecClient') as model:
  with pytest.raises(ValueError):generate_report(p,live=True)
 model.assert_not_called();assert not list((root/'run').glob('**/*.cpt'))


def test_missing_guidance_resume_bound_to_observed_absence(job):
 root,_=job;p=configure(root,'requirements_file');first=generate_report(p,live=True)
 with patch('report_agent.migration.generation_job.CodexExecClient') as model:assert generate_report(p,live=True,resume=True)==first
 model.assert_not_called();(root/'declared-guidance.txt').write_text('New actual source requirements')
 with pytest.raises(ValueError):generate_report(p,live=True,resume=True)
 assert Path(first['delivery_file']).exists()


def ledger(root,*,source_exists=True,tamper=False,confirmed=True):
 record={'report_id':'test','source_id':'source','table':'reviews','source_record_id':1,'original':{'payload':'{"reviewer":"Finance","notes":"Use accepted source scope"}'}}
 raw=json.dumps(record).encode();(root/'record.json').write_bytes(raw)
 d={'report_id':'test','parent_sha256':'a'*64,'candidate_sha256':'b'*64,'entries':[{'feedback_ref':'source:reviews:1','source':{'path':'record.json','sha256':hashlib.sha256(raw).hexdigest()},'instruction_confirmed':confirmed,'status':'engineering_pending','instruction':'Use accepted source scope'}]}
 if not source_exists:(root/'record.json').unlink()
 if tamper:(root/'record.json').write_bytes(raw+b' ')
 return json.dumps(d).encode()


def test_missing_accepted_guidance_archive_is_technical_pending(job):
 root,_=job;p=configure(root,'feedback_resolution_file',ledger(root,source_exists=False))
 with patch('report_agent.migration.generation_job.CodexExecClient') as model:result=generate_report(p,live=True)
 model.assert_not_called();assert result['report_delivered'] and not result['all_business_data_implemented']


def test_feedback_source_fingerprint_conflict_is_never_optional(job):
 root,_=job;p=configure(root,'feedback_resolution_file',ledger(root,tamper=True))
 with pytest.raises(ValueError,match='fingerprint'):generate_report(p,live=True)


def test_available_confirmed_guidance_reaches_generation_and_is_not_reasked(job):
 root,_=job;p=configure(root,'feedback_resolution_file',ledger(root))
 with patch('report_agent.migration.generation_job.CodexExecClient',return_value=f.Client()),patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
  factory.return_value.build.return_value.run.return_value=f.result('SELECT TOP 10 code AS code FROM dbo.new_items',7)
  result=generate_report(p,live=True)
 assert factory.call_count==1 and result['report_delivered']
 context=factory.call_args.args[1];assert context.human_guides[0]['instruction']=='Use accepted source scope'
 assert not result['human_approved']


@pytest.mark.parametrize('state',['generated','safe_rejected_sql'])
def test_unavailable_guidance_preserves_independently_source_bound_known_sql(job,monkeypatch,state):
 root,_=job;p=configure(root,'requirements_file');import report_agent.migration.generation_job as module
 real=module.CheckpointStore;sql='SELECT TOP 10 code AS code FROM dbo.new_items';refs=['schema:u9:table:dbo.new_items','schema:u9:column:dbo.new_items.code']
 def source_bound_store(*a,**kw):
  store=real(*a,**kw);row={'state':'generated' if state=='generated' else 'failed','name':'detail','schema_refs':refs,'usage_complete':True,'generation_tokens':0}
  row['sql' if state=='generated' else 'safe_rejected_sql']=sql;store.record('dataset-001',row);return store
 monkeypatch.setattr(module,'CheckpointStore',source_bound_store)
 with patch('report_agent.migration.generation_job.CodexExecClient') as model:result=generate_report(p,live=True)
 model.assert_not_called();assert b'dbo.new_items' in Path(result['delivery_file']).read_bytes()
 assert not result['all_business_data_implemented'] and not result['human_approved']


def test_unreadable_guidance_exception_is_not_model_or_delivery_text(job,monkeypatch):
 root,_=job;p=configure(root,'requirements_file');import report_agent.migration.generation_job as module;original=module._metadata_snapshot
 def blocked(path,*a,**kw):
  if Path(path).name=='declared-guidance.txt':raise PermissionError('SYNTHETIC-PRIVATE-GUIDANCE-ERROR')
  return original(path,*a,**kw)
 monkeypatch.setattr(module,'_metadata_snapshot',blocked)
 with patch('report_agent.migration.generation_job.CodexExecClient') as model:result=generate_report(p,live=True)
 model.assert_not_called();assert result['report_delivered'] and 'SYNTHETIC-PRIVATE-GUIDANCE-ERROR' not in json.dumps(result)


@pytest.mark.parametrize('change',[('instruction_confirmed','yes'),('source_path','../outside.json'),('candidate_sha256','bad')])
def test_parsed_guidance_confirmation_path_and_lineage_conflicts_are_hard(job,change):
 root,_=job;data=json.loads(ledger(root));field,value=change
 if field=='candidate_sha256':data[field]=value
 elif field=='source_path':data['entries'][0]['source']['path']=value
 else:data['entries'][0][field]=value
 p=configure(root,'feedback_resolution_file',json.dumps(data).encode())
 with pytest.raises(ValueError):generate_report(p,live=True)
 assert not list((root/'run').glob('**/*.cpt'))


@pytest.mark.parametrize('missing_first',[False,True])
def test_available_feedback_identity_conflict_is_not_hidden_by_other_missing_record(job,missing_first):
 root,_=job;data=json.loads(ledger(root));bad=json.loads((root/'record.json').read_text());bad['report_id']='other';raw=json.dumps(bad).encode();(root/'record.json').write_bytes(raw);data['entries'][0]['source']['sha256']=hashlib.sha256(raw).hexdigest()
 extra=dict(data['entries'][0]);extra['feedback_ref']='source:reviews:2';extra['source']={'path':'missing.json','sha256':'c'*64};data['entries'].append(extra)
 if missing_first:data['entries'].reverse()
 p=configure(root,'feedback_resolution_file',json.dumps(data).encode())
 with pytest.raises(ValueError,match='identity'):generate_report(p,live=True)


def test_explicit_confirmed_empty_instruction_is_not_hidden_by_missing_record(job):
 root,_=job;data=json.loads(ledger(root,source_exists=False));data['entries'][0]['instruction']=''
 p=configure(root,'feedback_resolution_file',json.dumps(data).encode())
 with pytest.raises(ValueError,match='instruction'):generate_report(p,live=True)
