import json,time
from pathlib import Path
import pytest
from report_agent.portal.core import Portal

def config(tmp_path):
 return {'root':str(tmp_path/'portal'),'profiles':{'sample':{'label':'合成示例','mode':'synthetic_fixture','organization':'DEMO','example_fields':[{'id':'order_number','label':'订单号','meaning':'order code'},{'id':'amount','label':'金额','meaning':'order amount'}]}}}
def request():return {'profile_id':'sample','title':'Synthetic orders','grain':'one row per order','fields':[{'id':'order_number','label':'订单号','meaning':'order code'},{'id':'amount','label':'金额','meaning':'order amount'}],'idempotency_key':'new-one'}
def wait(portal):
 for _ in range(100):
  if portal.process_next():continue
  return
 raise AssertionError('queue not drained')
def test_persistent_queue_and_explicit_two_role_confirmation(tmp_path):
 cfg=config(tmp_path);p=Portal(cfg);task=p.create(request(),'operator');assert Portal(cfg).list_tasks()[0]['id']==task['id']
 p.enqueue(task['id'],'prepare','operator');assert not p.enqueue(task['id'],'prepare','operator')['new_job']
 wait(p);details=p.detail(task['id'],'admin');assert details['status']=='awaiting_confirmation'
 candidate=details['candidate'];base={'candidate_sha256':candidate['sha256'],'decision':'accepted','notes':'SYSTEM_TEST_SYNTHETIC','idempotency_key':'a'}
 with pytest.raises(ValueError,match='实际报表生成'):
  p.final_review(task['id'],{'bundle_sha256':details['bundle_sha256'],'decision':'accepted','notes':'not ready','idempotency_key':'premature'}, {'role':'finance','reviewer':'Synthetic F'})
 with pytest.raises(ValueError):p.answer(task['id'],base,{'role':'operator','reviewer':'Operator'})
 with pytest.raises(ValueError):p.answer(task['id'],{**base,'candidate_sha256':'0'*64},{'role':'finance','reviewer':'F'})
 refs={o['name']:o['ref_id'] for o in candidate['column_options']}
 for role in ['finance','it']:
  for field,name in [('order_number','Code'),('amount','Amount')]:
   p.answer(task['id'],{**base,'field_id':field,'ref_id':refs[name],'idempotency_key':role+field},
            {'role':role,'reviewer':'Synthetic '+role})
 p.enqueue(task['id'],'prepare','operator');wait(p)
 details=p.detail(task['id'],'admin');base['candidate_sha256']=details['candidate']['sha256']
 p.answer(task['id'],base,{'role':'finance','reviewer':'Synthetic F'})
 assert 'report' not in p.detail(task['id'],'admin')['confirmation']['approved_scopes']['it']
 p.answer(task['id'],{**base,'idempotency_key':'b'},{'role':'it','reviewer':'Synthetic IT'})
 p.enqueue(task['id'],'generate','operator');wait(p)
 out=p.detail(task['id'],'admin');assert out['status']=='html_ready' and out['synthetic']
 assert p.report_file(task['id'],'index.html')[0].startswith(b'<!doctype')
 assert Portal(cfg).detail(task['id'],'admin')['confirmation']['answers']
 saved=p.final_review(task['id'],{'bundle_sha256':out['bundle_sha256'],'decision':'accepted','notes':'SYSTEM_TEST_SYNTHETIC final','idempotency_key':'final-one'},{'role':'finance','reviewer':'Synthetic F'})
 assert saved['saved'] and Portal(cfg).detail(task['id'],'admin')['final_reviews']
 with pytest.raises(ValueError):p.final_review(task['id'],{'bundle_sha256':'0'*64},{'role':'it','reviewer':'IT'})
 with pytest.raises(ValueError):p.report_file(task['id'],'../../job.json')

def test_duplicate_create_and_private_profile_boundary(tmp_path):
 p=Portal(config(tmp_path));a=p.create(request(),'o');assert p.create(request(),'o')['id']==a['id']
 with pytest.raises(ValueError):p.create({**request(),'title':'Different'},'o')
 with pytest.raises(ValueError):p.create({**request(),'profile_id':'unknown','idempotency_key':'z'},'o')
 assert 'root' not in str(p.public_profiles())

def test_revision_does_not_inherit_approval_and_recovery_does_not_replay_running(tmp_path):
 cfg=config(tmp_path);p=Portal(cfg);task=p.create(request(),'o');p.enqueue(task['id'],'prepare','o')
 job=p.store.claim();assert job
 recovered=Portal(cfg);assert recovered.detail(task['id'],'admin')['status']=='interrupted'
 assert not recovered.process_next()
 child=recovered.create({**request(),'idempotency_key':'revision','parent_id':task['id']},'o')
 assert child['report_id']==task['report_id'] and child['revision']=='r2'
 assert recovered.detail(child['id'],'admin')['candidate'] is None

def test_revision_uses_prior_feedback_as_guidance_without_inheriting_approval(tmp_path):
 p=Portal(config(tmp_path));task=p.create(request(),'o');p.enqueue(task['id'],'prepare','o');wait(p)
 previous=p.detail(task['id'],'admin')
 p.answer(task['id'],{'candidate_sha256':previous['candidate']['sha256'],'decision':'rejected',
     'notes':'SYSTEM_TEST_SYNTHETIC: change amount label','idempotency_key':'feedback'},
     {'role':'finance','reviewer':'Synthetic F'})
 child=p.create({**request(),'idempotency_key':'child-feedback','parent_id':task['id']},'o')
 details=p.detail(child['id'],'admin')
 assert any('change amount label' in s for s in details['requirement']['unknowns'])
 assert details['confirmation'] is None
 directory=Path(p.store.get(child['id'])['data']['directory'])
 saved=json.loads((directory/'previous-feedback.json').read_text(encoding='utf8'))
 assert saved['automatic_approval'] is False
 assert saved['candidate_sha256']==previous['candidate']['sha256']
 assert len(p.detail(task['id'],'admin')['confirmation']['answers'])==1
