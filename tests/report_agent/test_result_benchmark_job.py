import hashlib,json,tempfile,unittest
from unittest.mock import patch
from pathlib import Path
from report_agent.evaluation.result_job import run_job


def test_empty_reference_can_be_stable_without_proving_candidate_correct(tmp_path):
 raw=b'<WorkBook><TableDataMap><TableData name="x"><Query>SELECT 1 AS n</Query></TableData></TableDataMap></WorkBook>'
 for name in ['reference','candidate']:(tmp_path/(name+'.cpt')).write_bytes(raw)
 context={'target_id':'fixture','data_version':'stable','parameters':{}}
 job={'case_id':'empty','candidate_cpt':'candidate.cpt','reference_cpt':'reference.cpt',
      'context':context,'views':[{'id':'v'}],'max_rows':10,'executor_command':['fake']}
 (tmp_path/'job.json').write_text(json.dumps(job))
 def broker(command,**kwargs):
  request=json.loads(Path(command[-3]).read_text())
  assert not request['views'][0].get('allow_empty')
  packet={'cpt_sha256':request['cpt_sha256'],'context':context,'complete':True,'truncated':False,
          'views':{'v':{'columns':[{'name':'n','type':'integer'}],'rows':[]}}}
  Path(command[-1]).write_text(json.dumps(packet))
 with patch('report_agent.evaluation.result_job.subprocess.run',side_effect=broker):
  result=run_job(tmp_path/'job.json',tmp_path/'out',execute=True)
 assert result.get('reference_stability_verified') is True
 assert result['score'] is None and result['primary_score'] is None
 assert result['field_score']['known_expected_fields']==1
 assert result['field_score']['evaluated_fields']==0


class JobTests(unittest.TestCase):
 def test_import_cpt_and_bound_results_scores_without_model_or_database(self):
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp);context={'target_id':'fixture','data_version':'v1','parameters':{}}
   for name,sql in [('candidate','SELECT 1'),('reference','SELECT 1 AS n')]:
    raw=('<WorkBook><TableDataMap><TableData name="x"><Query>'+sql+'</Query></TableData></TableDataMap></WorkBook>').encode()
    (p/(name+'.cpt')).write_bytes(raw)
    receipt={'cpt_sha256':hashlib.sha256(raw).hexdigest(),'context':context,'complete':True,'truncated':False,'views':{'sheet':{'columns':[{'name':'n','type':'integer'}],'rows':[[1]]}}}
    (p/(name+'.json')).write_text(json.dumps(receipt))
   job={'case_id':'fixture','candidate_cpt':'candidate.cpt','reference_cpt':'reference.cpt','candidate_results':'candidate.json','reference_results':'reference.json','context':context,'views':[{'id':'sheet'}],'max_rows':10}
   (p/'job.json').write_text(json.dumps(job))
   result=run_job(p/'job.json',p/'out')
   self.assertEqual(result['score'],100);self.assertEqual(result['mode'],'imported_results')
   self.assertFalse(result['model_called']);self.assertFalse(result['executor_called'])
   self.assertTrue((p/'out/result.json').exists())
   with self.assertRaises(FileExistsError):run_job(p/'job.json',p/'out')

 def test_missing_artifact_has_no_score_or_sensitive_error(self):
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp);(p/'job.json').write_text(json.dumps({'case_id':'missing','candidate_cpt':'absent.cpt','reference_cpt':'also-absent.cpt'}))
   result=run_job(p/'job.json',p/'out')
   self.assertEqual(result['state'],'execution_failed');self.assertIsNone(result['score'])
   self.assertEqual(result['error_type'],'CPTParseError')

 def test_generate_requires_authorization_flag(self):
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp);(p/'job.json').write_text(json.dumps({'case_id':'blocked'}))
   result=run_job(p/'job.json',p/'out',generate=True)
   self.assertFalse(result['model_called']);self.assertEqual(result['state'],'execution_failed')

 def test_generation_uses_fixed_prompt_and_existing_entrypoint(self):
  import sys,types
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp);raw=b'<WorkBook><TableDataMap><TableData name="x"><Query>SELECT 1</Query></TableData></TableDataMap></WorkBook>'
   (p/'ref.cpt').write_bytes(raw);context={'target_id':'fixture','data_version':'v1','parameters':{}}
   receipt={'cpt_sha256':hashlib.sha256(raw).hexdigest(),'context':context,'complete':True,'truncated':False,'views':{'v':{'columns':[{'name':'n','type':'integer'}],'rows':[[1]]}}}
   (p/'rows.json').write_text(json.dumps(receipt));(p/'generation.json').write_text(json.dumps({'source_cpt':'ref.cpt','output':'unused'}))
   calls=[]
   def fake(path,live=False):
    g=json.loads(path.read_text());calls.append(live)
    self.assertIn('Different SQL implementations are acceptable',Path(g['requirements_file']).read_text())
    if not live:return {'state':'preflight'}
    target=Path(g['output'])/'candidate.cpt';target.parent.mkdir();target.write_bytes(raw)
    return {'candidate_generated':True,'candidate_file':str(target),'generation_tokens':1}
   module=types.ModuleType('report_agent.migration.generation_job');module.generate_report=fake
   job={'case_id':'gen','generation_job':'generation.json','reference_cpt':'ref.cpt','reference_results':'rows.json','candidate_results':'rows.json','context':context,'views':[{'id':'v'}],'max_rows':10}
   (p/'job.json').write_text(json.dumps(job))
   with patch.dict(sys.modules,{'report_agent.migration.generation_job':module}):result=run_job(p/'job.json',p/'out',generate=True,allow_model_input=True)
   self.assertEqual(calls,[False,True]);self.assertEqual(result['score'],100)
   self.assertTrue(result['model_called']);self.assertIn('fixed_prompt_sha256',result)

class BracketTests(unittest.TestCase):
 def test_one_failed_view_does_not_prevent_evaluating_the_other(self):
  import subprocess
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp);raw=b'<WorkBook><TableDataMap><TableData name="x"><Query>SELECT 1 AS n</Query></TableData></TableDataMap></WorkBook>'
   (p/'candidate.cpt').write_bytes(raw);(p/'reference.cpt').write_bytes(raw)
   context={'target_id':'fixture','data_version':'bracket','parameters':{}}
   job={'case_id':'views','candidate_cpt':'candidate.cpt','reference_cpt':'reference.cpt','context':context,'views':[{'id':'bad'},{'id':'good'}],'max_rows':10,'executor_command':['fake']}
   (p/'job.json').write_text(json.dumps(job));seen=[]
   def broker(command,**kwargs):
    request=json.loads(Path(command[-3]).read_text());key=request['views'][0]['id'];seen.append(key)
    if key=='bad':raise subprocess.CalledProcessError(1,command)
    receipt={'cpt_sha256':request['cpt_sha256'],'context':context,'complete':True,'truncated':False,'views':{key:{'columns':[{'name':'n','type':'integer'}],'rows':[[1]]}}}
    Path(command[-1]).write_text(json.dumps(receipt))
   with patch('report_agent.evaluation.result_job.subprocess.run',side_effect=broker):
    result=run_job(p/'job.json',p/'out',execute=True)
   self.assertIn('good',seen)
   self.assertEqual(result['view_results'][1]['field_accuracy'],100)
   self.assertEqual(result['view_evaluation_coverage'],.5)
   self.assertIsNone(result['field_accuracy'])

 def test_invalid_job_still_saves_a_diagnostic_result(self):
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp);(p/'job.json').write_text('{broken')
   result=run_job(p/'job.json',p/'out')
   self.assertEqual(result['failure_stage'],'job_validation')
   self.assertIsNone(result['score'])
   self.assertTrue((p/'out/result.json').exists())

 def test_generation_delivery_is_evaluated_even_when_some_queries_are_pending(self):
  import sys,types
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp);raw=b'<WorkBook><TableDataMap><TableData name="v"><Query>SELECT 1 AS n</Query></TableData></TableDataMap></WorkBook>'
   (p/'ref.cpt').write_bytes(raw);(p/'delivery.cpt').write_bytes(raw)
   context={'target_id':'fixture','data_version':'v1','parameters':{}}
   base={'cpt_sha256':hashlib.sha256(raw).hexdigest(),'context':context,'complete':True,'truncated':False,'views':{'v':{'columns':[{'name':'n','type':'integer'}],'rows':[[1]]}}}
   (p/'ref.json').write_text(json.dumps(base));base['views']['v']['rows']=[]
   (p/'candidate.json').write_text(json.dumps(base));(p/'generation.json').write_text('{}')
   def fake(path,live=False):
    return {'candidate_generated':False,'report_delivered':True,'delivery_file':str(p/'delivery.cpt'),'delivery_state':'partial_with_pending'} if live else {'state':'preflight'}
   module=types.ModuleType('report_agent.migration.generation_job');module.generate_report=fake
   job={'case_id':'partial','generation_job':'generation.json','reference_cpt':'ref.cpt','reference_results':'ref.json','candidate_results':'candidate.json','context':context,'views':[{'id':'v'}],'max_rows':10}
   (p/'job.json').write_text(json.dumps(job))
   with patch.dict(sys.modules,{'report_agent.migration.generation_job':module}):result=run_job(p/'job.json',p/'out',generate=True,allow_model_input=True)
   self.assertEqual(result['score'],0)
   self.assertEqual(result['field_accuracy'],0)
   self.assertFalse(result['generation']['candidate_generated'])

 def test_reference_drift_cannot_get_numeric_score(self):
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp);raw=b'<WorkBook><TableDataMap><TableData name="x"><Query>SELECT 1</Query></TableData></TableDataMap></WorkBook>'
   (p/'candidate.cpt').write_bytes(raw);(p/'reference.cpt').write_bytes(raw)
   context={'target_id':'synthetic-only','data_version':'bracket-attempt','parameters':{}}
   job={'case_id':'synthetic-drift','candidate_cpt':'candidate.cpt','reference_cpt':'reference.cpt','context':context,'views':[{'id':'v'}],'max_rows':10,'executor_command':['synthetic-broker']}
   (p/'job.json').write_text(json.dumps(job));calls=[]
   def broker(command,**kwargs):
    request=json.loads(Path(command[-3]).read_text());output=Path(command[-1]);calls.append(request)
    receipt={'cpt_sha256':request['cpt_sha256'],'context':context,'complete':True,'truncated':False,'views':{'v':{'columns':[{'name':'x','type':'integer'}],'rows':[[2 if len(calls)==3 else 1]]}}}
    output.write_text(json.dumps(receipt))
   with patch('report_agent.evaluation.result_job.subprocess.run',side_effect=broker):
    result=run_job(p/'job.json',p/'out',execute=True)
   self.assertEqual(len(calls),3)
   self.assertEqual(result['state'],'not_comparable');self.assertIsNone(result['score'])
   self.assertTrue((p/'out/reference-stability.json').exists())
