from tests.report_agent.test_html_portal import config, request, wait
from report_agent.portal.core import Portal, read
import pytest


def test_excel_freeform_notes_are_guidance_not_unresolved_decisions(tmp_path):
 cfg=config(tmp_path);cfg['workflow_mode']='excel_it';p=Portal(cfg)
 task=p.create({**request(),'notes':'Demo'},'member')
 directory,_=p._paths(p.store.get(task['id']))
 requirement=read(directory/'requirement.json')
 assert requirement['unknowns']==[] and requirement['guidance']==['Demo']


def test_generate_prepares_saved_fields_without_browser_prepare(tmp_path,monkeypatch):
 from report_agent.requirements.contracts import artifact_hash
 cfg=config(tmp_path);cfg['workflow_mode']='excel_it';p=Portal(cfg)
 t=p.create(request(),'member');p.enqueue(t['id'],'prepare','member');wait(p);d=p.detail(t['id'],'it')
 for field,name in [('order_number','Code'),('amount','Amount')]:
  ref=next(o['ref_id'] for o in d['candidate']['column_options'] if o['name']==name)
  p.answer(t['id'],dict(candidate_sha256=d['candidate']['sha256'],field_id=field,ref_id=ref,decision='accepted',notes='',idempotency_key=field),{'role':'it','reviewer':'Test'})
 calls=[]
 def sample(candidate,*args,**kwargs):
  assert candidate['query_contract'] and len(candidate['selected_fields'])==2
  calls.append(candidate['sha256'])
  s={'columns':[{'name':'order_number','type':'text'},{'name':'amount','type':'decimal'}],'rows':[['SYNTHETIC','12']],'complete':False,'query_sha256':'a'*64,'parameters_sha256':'b'*64,'source_id':'synthetic','executed_at':None}
  s['sha256']=artifact_hash(s);return {'snapshot':s}
 monkeypatch.setattr('report_agent.requirements.preview.preview_candidate',sample)
 p.enqueue(t['id'],'generate','member');wait(p)
 current=p.detail(t['id'],'it')
 assert current['status']=='html_ready' and len(calls)==1
 assert current['candidate']['selected_fields']==current['field_selection']['consensus']


def test_saving_changed_field_evidence_invalidates_previous_resolution(tmp_path):
 from report_agent.requirements.contracts import artifact_hash
 from report_agent.requirements.workflow import _write
 cfg=config(tmp_path);cfg['workflow_mode']='excel_it';p=Portal(cfg)
 t=p.create(request(),'member');p.enqueue(t['id'],'prepare','member');wait(p);d=p.detail(t['id'],'it')
 account={'role':'it','reviewer':'Test'}
 for field,name in [('order_number','Code'),('amount','Amount')]:
  ref=next(o['ref_id'] for o in d['candidate']['column_options'] if o['name']==name)
  p.answer(t['id'],dict(candidate_sha256=d['candidate']['sha256'],field_id=field,ref_id=ref,decision='accepted',notes='selected',idempotency_key=field),account)
 p.enqueue(t['id'],'prepare','member');wait(p)
 task=p.store.get(t['id']);_,root=p._paths(task);c=p._candidate(task)
 c['execution_resolution']={'policy':'OLD_RESOLUTION_SHOULD_NOT_SURVIVE'};c['selection_resolution_policy']='OLD'
 c['sha256']=artifact_hash(c);_write(root/'candidate.json',c)
 ref=c['selected_fields']['amount']
 p.answer(t['id'],dict(candidate_sha256=c['sha256'],field_id='amount',ref_id=ref,decision='accepted',notes='updated selection evidence',idempotency_key='new-evidence'),account)
 p.enqueue(t['id'],'prepare','member');wait(p)
 current=p._candidate(p.store.get(t['id']))
 assert not current.get('execution_resolution') and not current.get('selection_resolution_policy')

@pytest.mark.parametrize('role',['operator','finance','it'])
def test_every_excel_member_can_complete_report(tmp_path,role):
 cfg=config(tmp_path);cfg['workflow_mode']='excel_it';p=Portal(cfg)
 account={'role':role,'reviewer':'Member '+role}
 t=p.create(request(),role);p.enqueue(t['id'],'prepare',role);wait(p)
 d=p.detail(t['id'],role)
 assert d['candidate']['column_options'] and d['confirmation']
 for f,n in [('order_number','Code'),('amount','Amount')]:
  o=next(o for o in d['candidate']['column_options'] if o['name']==n)
  p.answer(t['id'],dict(candidate_sha256=d['candidate']['sha256'],field_id=f,ref_id=o['ref_id'],decision='accepted',notes='member mapping',idempotency_key=f),account)
 p.enqueue(t['id'],'prepare',role);wait(p);d=p.detail(t['id'],role)
 p.answer(t['id'],dict(candidate_sha256=d['candidate']['sha256'],decision='accepted',notes='confirmed',idempotency_key='plan'),account)
 p.enqueue(t['id'],'generate',role);wait(p);d=p.detail(t['id'],role)
 assert d['status']=='html_ready'
 assert p.final_review(t['id'],dict(bundle_sha256=d['bundle_sha256'],decision='accepted',notes='checked',idempotency_key='final'),account)['saved']
 assert d['confirmation']['answers'][-1]['reviewer']=='Member '+role
 submission=dict(candidate_sha256=d['candidate']['sha256'],bundle_sha256=d['bundle_sha256'],idempotency_key='submit')
 assert p.submit_report(t['id'],submission,account)['saved']
 assert p.submit_report(t['id'],submission,account)['saved']
 reopened=Portal(cfg).detail(t['id'],role)
 assert len(reopened['submissions'])==1 and reopened['submissions'][0]['reviewer']=='Member '+role
 with pytest.raises(ValueError):p.submit_report(t['id'],{**submission,'bundle_sha256':'wrong','idempotency_key':'stale'},account)

@pytest.mark.parametrize('has_data',[False,True])
def test_unconfirmed_plan_delivers_warning_html_without_approval(tmp_path,monkeypatch,has_data):
 from report_agent.requirements.contracts import artifact_hash
 cfg=config(tmp_path);cfg['workflow_mode']='excel_it';p=Portal(cfg)
 t=p.create(request(),'member');p.enqueue(t['id'],'prepare','member');wait(p);d=p.detail(t['id'],'it')
 for f,n in [('order_number','Code'),('amount','Amount')]:
  ref=next(o['ref_id'] for o in d['candidate']['column_options'] if o['name']==n)
  p.answer(t['id'],dict(candidate_sha256=d['candidate']['sha256'],field_id=f,ref_id=ref,decision='accepted',notes='mapping',idempotency_key=f),{'role':'operator','reviewer':'Member'})
 p.enqueue(t['id'],'prepare','member');wait(p)
 calls=[]
 def sample(*args,**kw):
  calls.append(kw)
  if not has_data:raise ValueError('Unverified scope; query refused')
  s={'columns':[{'name':'order_number','type':'text'},{'name':'amount','type':'decimal'}], 'rows':[['REAL-SAMPLE','12.00']], 'complete':True,'query_sha256':'a'*64,'parameters_sha256':'b'*64,'source_id':'synthetic','executed_at':None}
  s['sha256']=artifact_hash(s);return {'snapshot':s}
 monkeypatch.setattr('report_agent.requirements.preview.preview_candidate',sample)
 task=p.store.get(t['id']);_,root=p._paths(task)
 from report_agent.requirements.workflow import _write
 status=read(root/'status.json');status['pending']=['HISTORICAL_DELIVERY_ONLY_WARNING'];_write(root/'status.json',status)
 p.enqueue(t['id'],'generate','member');wait(p);d=p.detail(t['id'],'operator')
 assert d['status']=='html_ready' and d['report_url'] and d['pending'] and calls
 assert 'HISTORICAL_DELIVERY_ONLY_WARNING' not in d['pending']
 assert not any('真实样本' in w for w in d['pending']) if not has_data else True
 assert d['delivery_scope']==('partial' if has_data else 'no_data')
 assert d['workflow_stage']==('generated' if has_data else 'data_pending')
 if not has_data:
  event=next(e for e in p.store.events() if e['task_id']==t['id'])
  assert event['kind']=='retrieval_pending' and '成功' not in event['message']
 assert not d['confirmation']['approved_scopes']['it']
 q=d['warning_questions'][0]
 reply=dict(candidate_sha256=d['candidate']['sha256'],bundle_sha256=d['bundle_sha256'],warning_id=q['id'],role='finance',answer='Synthetic reply only',idempotency_key='warning-reply')
 account={'role':'it','reviewer':'Actual member'}
 assert p.answer_warning(t['id'],reply,account,'actual-login')['saved']
 assert p.answer_warning(t['id'],reply,account,'actual-login')['saved']
 stored=Portal(cfg).detail(t['id'],'operator')['warning_answers']
 assert len(stored)==1 and stored[0]['actor']=='actual-login' and stored[0]['role']=='finance' and stored[0]['reviewer']=='Actual member'
 with pytest.raises(ValueError):p.answer_warning(t['id'],{**reply,'warning_id':'not-real','idempotency_key':'bad'},account,'actual-login')
 with pytest.raises(ValueError):p.answer_warning(t['id'],{**reply,'bundle_sha256':'stale','idempotency_key':'stale'},account,'actual-login')
 assert Portal(cfg).detail(t['id'],'operator')['pending']==d['pending']
 with pytest.raises(ValueError):p.final_review(t['id'],dict(bundle_sha256=d['bundle_sha256'],decision='accepted',notes='not approved',idempotency_key='cannot-approve'),{'role':'operator','reviewer':'Member'})
 p.answer(t['id'],dict(candidate_sha256=d['candidate']['sha256'],decision='accepted',notes='plan now checked',idempotency_key='later-confirmation'),{'role':'operator','reviewer':'Member'})
 p.enqueue(t['id'],'generate','member');wait(p);full=p.detail(t['id'],'operator')
 assert full['status']=='html_ready' and full['delivery_scope']=='full' and not full['warning_delivery']

def test_it_notes_change_replans_even_when_column_unchanged(tmp_path):
 cfg=config(tmp_path);cfg['workflow_mode']='excel_it';p=Portal(cfg);t=p.create(request(),'user');p.enqueue(t['id'],'prepare','user');wait(p)
 d=p.detail(t['id'],'it');refs={o['name']:o['ref_id'] for o in d['candidate']['column_options']}
 for f,n in [('order_number','Code'),('amount','Amount')]:
  p.answer(t['id'],dict(candidate_sha256=d['candidate']['sha256'],field_id=f,ref_id=refs[n],decision='accepted',notes='first',idempotency_key=f),{'role':'it','reviewer':'IT'})
 p.enqueue(t['id'],'prepare','user');wait(p);first=p.detail(t['id'],'it')
 p.answer(t['id'],dict(candidate_sha256=first['candidate']['sha256'],field_id='amount',ref_id=refs['Amount'],decision='accepted',notes='Corrected amount meaning',idempotency_key='new-notes'),{'role':'it','reviewer':'IT'})
 p.enqueue(t['id'],'generate','IT');wait(p)
 stale=p.detail(t['id'],'it');assert stale['status']=='html_ready' and stale['delivery_scope']=='no_data'
 p.enqueue(t['id'],'prepare','IT');wait(p);second=p.detail(t['id'],'it')
 assert second['candidate']['sha256']!=first['candidate']['sha256']
 assert second['candidate']['selection_sha256']==second['field_selection']['sha256']
 assert not second['confirmation']['approved_scopes']['it']
 c=p._candidate(p.store.get(t['id']))
 assert any(r['notes']=='Corrected amount meaning' for r in c['field_selection_evidence'])

def test_it_only_lifecycle(tmp_path):
 cfg=config(tmp_path);cfg['workflow_mode']='excel_it';p=Portal(cfg)
 t=p.create(request(),'user');p.enqueue(t['id'],'prepare','user');wait(p)
 d=p.detail(t['id'],'it');assert d['candidate']['review_roles']==['it']
 base={'candidate_sha256':d['candidate']['sha256'],'decision':'accepted','notes':'synthetic','idempotency_key':'x'}
 with pytest.raises(ValueError):p.answer(t['id'],base,{'role':'finance','reviewer':'F'}) # fields not yet applied
 for f,n in [('order_number','Code'),('amount','Amount')]:
  o=next(o for o in d['candidate']['column_options'] if o['name']==n)
  p.answer(t['id'],{**base,'field_id':f,'ref_id':o['ref_id'],'idempotency_key':f},{'role':'it','reviewer':'IT'})
 p.enqueue(t['id'],'prepare','user');wait(p);d=p.detail(t['id'],'it')
 p.answer(t['id'],{**base,'candidate_sha256':d['candidate']['sha256']},{'role':'it','reviewer':'IT'})
 p.enqueue(t['id'],'generate','user');wait(p);d=p.detail(t['id'],'operator')
 assert d['status']=='html_ready';assert d['confirmation'];assert d['field_selection'];assert d['candidate']['column_options'];assert d['candidate']['query_contract']
 final={'bundle_sha256':d['bundle_sha256'],'decision':'accepted','notes':'synthetic','idempotency_key':'final'}
 assert p.final_review(t['id'],{**final,'idempotency_key':'it-final'},{'role':'it','reviewer':'IT'})['saved']
 assert p.final_review(t['id'],final,{'role':'operator','reviewer':'user'})['saved']
 assert Portal(cfg).detail(t['id'],'operator')['final_reviews'][-1]['role']=='operator'
 from report_agent.requirements.workflow import _write
 _,root=p._paths(p.store.get(t['id']));status=read(root/'status.json')
 _write(root/'status.json',{**status,'pending':['unresolved delivery']})
 with pytest.raises(ValueError):p.final_review(t['id'],{**final,'idempotency_key':'pending'}, {'role':'operator','reviewer':'user'})
 _write(root/'status.json',{**status,'delivery_scope':'partial'})
 with pytest.raises(ValueError):p.final_review(t['id'],{**final,'idempotency_key':'partial'}, {'role':'operator','reviewer':'user'})

def test_manual_guidance_is_candidate_bound_and_never_unknown_execution(tmp_path):
 cfg=config(tmp_path);cfg['workflow_mode']='excel_it';p=Portal(cfg)
 t=p.create(request(),'user');p.enqueue(t['id'],'prepare','user');wait(p)
 d=p.detail(t['id'],'it');base={'candidate_sha256':d['candidate']['sha256'],'decision':'accepted','notes':'raw guidance','field_id':'amount','ref_id':'ignored','idempotency_key':'unknown','manual_field':'dbo.Unverified.Amount'}
 a=p.answer(t['id'],base,{'role':'it','reviewer':'IT'})
 assert a['decision']=='needs_explanation' and a['selection']['ref_id'] is None
 assert 'dbo.Unverified.Amount' in a['notes'] and 'raw guidance' in a['notes']
 assert Portal(cfg).detail(t['id'],'it')['field_selection']['needs_explanation_fields']==['amount']
 with pytest.raises(ValueError):p.enqueue(t['id'],'generate','user')
 c=p._candidate(p.store.get(t['id']));from report_agent.requirements.field_selection import column_options
 option=column_options(c)[0]
 records=c['schema_records']
 records[option['ref_id']]['verified_in_database']=True
 from report_agent.requirements.contracts import artifact_hash
 from report_agent.requirements.workflow import _write
 c['sha256']=artifact_hash(c);_,root=p._paths(p.store.get(t['id']));_write(root/'candidate.json',c)
 base['candidate_sha256']=c['sha256']
 verified=next(o for o in column_options(c) if o['verified_in_database'])
 a=p.answer(t['id'],{**base,'idempotency_key':'known','manual_field':verified['table']+'.'+verified['name']},{'role':'it','reviewer':'IT'})
 assert a['selection']['ref_id']==verified['ref_id']
 assert a['decision']=='accepted'

def test_excel_import_exact_source_binding(tmp_path):
 from report_agent.requirements.workflow import _write
 cfg=config(tmp_path);cfg['workflow_mode']='excel_it';p=Portal(cfg);body=request()
 sha='a'*64;record={'filename':'template.xlsx','sha256':sha,'sheets':[{'name':'Report','fields':body['fields'],'sample_rows':[['never result']]}]}
 _write(p.root/'imports'/(sha+'.json'),record)
 excel={'filename':'template.xlsx','sha256':sha,'sheet':'Report','query_fields':['amount']}
 t=p.create({**body,'excel_import':excel},'user');directory,_=p._paths(p.store.get(t['id']))
 assert read(directory/'job.json')['presentation']['query_fields']==['amount']
 assert read(directory/'excel-import.json')==excel
 assert 'never result' not in (directory/'requirement.json').read_text(encoding='utf8')
 with pytest.raises(ValueError):p.create({**body,'idempotency_key':'bad','excel_import':{**excel,'query_fields':['not_column']}},'user')
 with pytest.raises(ValueError):p.create({**body,'idempotency_key':'bad2','excel_import':{**excel,'filename':'../forged.xlsx'}},'user')
 with pytest.raises(ValueError):p.create({**body,'idempotency_key':'bad3','fields':body['fields'][:1],'excel_import':excel},'user')


def test_plan_guidance_preserves_choices_and_replans_without_report_approval(tmp_path):
 cfg=config(tmp_path);cfg['workflow_mode']='excel_it';p=Portal(cfg)
 t=p.create(request(),'user');p.enqueue(t['id'],'prepare','user');wait(p);d=p.detail(t['id'],'it')
 refs={o['name']:o['ref_id'] for o in d['candidate']['column_options']}
 for f,n in [('order_number','Code'),('amount','Amount')]:
  p.answer(t['id'],dict(candidate_sha256=d['candidate']['sha256'],field_id=f,ref_id=refs[n],decision='accepted',notes='original notes',idempotency_key=f),{'role':'it','reviewer':'IT'})
 p.enqueue(t['id'],'prepare','user');wait(p);d=p.detail(t['id'],'it');old=d['field_selection']['consensus']
 body=dict(candidate_sha256=d['candidate']['sha256'],notes='Organization column contains DEMO; one row per order',idempotency_key='guidance')
 p.save_plan_guidance(t['id'],{**body,'idempotency_key':'user-guidance'},{'role':'operator','reviewer':'User'})
 p.save_plan_guidance(t['id'],body,{'role':'it','reviewer':'IT'})
 assert p.detail(t['id'],'it')['field_selection']['consensus']==old
 p.enqueue(t['id'],'prepare','IT');wait(p);new=p.detail(t['id'],'it')
 assert new['candidate']['sha256']!=d['candidate']['sha256']
 assert new['field_selection']['consensus']==old
 assert not new['confirmation']['approved_scopes']['it']
 c=p._candidate(p.store.get(t['id']))
 assert any('original notes' in a['notes'] and 'one row per order' in a['notes'] for a in c['field_selection_evidence'])

def test_excel_selected_fields_are_authoritative_subset(tmp_path):
 cfg=config(tmp_path);cfg['workflow_mode']='excel_it';profile=cfg['profiles']['sample'];profile['mode']='enterprise'
 for k in ('runtime','index'):
  f=tmp_path/(k+'.json');f.write_text('{}');profile[k]=str(f)
 p=Portal(cfg);body=request();fields=body['fields'];sha='a'*64
 (p.root/'imports').mkdir(exist_ok=True)
 from report_agent.requirements.workflow import _write
 _write(p.root/'imports'/(sha+'.json'),{'filename':'test.xlsx','sha256':sha,'sheets':[{'name':'Sheet1','fields':fields}]})
 body['fields']=fields[:1];body['excel_import']={'filename':'test.xlsx','sha256':sha,'sheet':'Sheet1','query_fields':[],'field_ids':[fields[0]['id']]}
 task=p.create(body,'member');d=p.detail(task['id'],'it')
 assert d['requirement']['fields']==fields[:1]
 body['idempotency_key']='tampered';body['fields']=fields
 with pytest.raises(ValueError):p.create(body,'member')

@pytest.mark.parametrize('failure',[ValueError,TimeoutError,RuntimeError])
def test_excel_generation_returns_html_when_plan_cannot_be_built(tmp_path,monkeypatch,failure):
 cfg=config(tmp_path);cfg['workflow_mode']='excel_it';p=Portal(cfg)
 t=p.create(request(),'member');p.enqueue(t['id'],'prepare','member');wait(p);d=p.detail(t['id'],'it')
 for f,n in [('order_number','Code'),('amount','Amount')]:
  ref=next(o['ref_id'] for o in d['candidate']['column_options'] if o['name']==n)
  p.answer(t['id'],dict(candidate_sha256=d['candidate']['sha256'],field_id=f,ref_id=ref,decision='accepted',notes='',idempotency_key=f),{'role':'it','reviewer':'IT'})
 def reject(*args,**kwargs):raise failure('Cannot build join plan')
 p.runner=reject
 p.enqueue(t['id'],'generate','member');wait(p)
 result=p.detail(t['id'],'it');assert result['status']=='html_ready' and result['report_url'] and result['warning_delivery']
 raw,_=p.report_file(t['id'],'index.html');html=raw.decode('utf8')
 assert all(f['label'] in html for f in result['requirement']['fields'])
 assert result['delivery_scope']=='no_data'
 assert result['retrieval_status']=='not_retrieved' and result['row_count']==0

def test_same_excel_content_can_be_uploaded_with_new_filename(tmp_path):
 cfg=config(tmp_path);cfg['workflow_mode']='excel_it';p=Portal(cfg)
 body=request();sha='b'*64
 from report_agent.requirements.workflow import _write
 _write(p.root/'imports'/(sha+'.json'),{'filename':'original.xlsx','sha256':sha,'sheets':[{'name':'Sheet1','fields':body['fields']}]})
 body['excel_import']={'filename':'renamed.xlsx','sha256':sha,'sheet':'Sheet1','field_ids':[f['id'] for f in body['fields']],'query_fields':[]}
 t=p.create(body,'member');assert t['id']
 assert read(p.root/'imports'/(sha+'.json'))['filename']=='original.xlsx'
