from pathlib import Path
import json
import pytest
from report_agent.portal.core import Portal
from tests.report_agent.test_html_portal import config,request,wait


def prepared(tmp_path):
    p=Portal(config(tmp_path));t=p.create(request(),'o');p.enqueue(t['id'],'prepare','o');wait(p)
    return p,t,p.detail(t['id'],'it')


def test_excel_rejection_queues_one_rescan_and_allows_confirmed_subset(tmp_path):
    cfg=config(tmp_path);p=Portal(cfg)
    p.config['workflow_mode']='excel_it'
    task=p.create(request(),'o');p.enqueue(task['id'],'prepare','o');wait(p)
    p.config['workflow_mode']='legacy'
    _, root=p._paths(p.store.get(task['id']))
    from report_agent.requirements.workflow import _write
    from report_agent.requirements.contracts import artifact_hash
    candidate=p._candidate(p.store.get(task['id']))
    candidate['review_roles']=['it']
    candidate['sha256']=artifact_hash(candidate)
    _write(root/'candidate.json',candidate)
    p.config['workflow_mode']='excel_it'
    snapshot=p.detail(task['id'],'it')
    choose(p,task,snapshot,'it','order_number','schema:u9:column:dbo.Orders.Code')
    answer=choose(p,task,snapshot,'it','amount',None,'rejected',key='new-return')
    assert choose(p,task,snapshot,'it','amount',None,'rejected',key='new-return')==answer
    jobs=p.store.jobs(task['id'])
    assert [job['action'] for job in jobs].count('alternatives')==1
    assert p.enqueue(task['id'],'generate','o')['new_job']


def test_returned_first_choice_exposes_next_rank_without_accepting_it(tmp_path):
    from report_agent.portal.field_refinement import find_alternatives, replacement_fields
    first='schema:u9:column:dbo.Orders.Code'
    second='schema:u9:column:dbo.Orders.Org'
    fields=[{'field_id':'order_number','alternatives':[
        {'ref_id':first,'name':'Code','recommendation_origin':'agent'},
        {'ref_id':second,'name':'Org','recommendation_origin':'agent'}]}]
    receipt={'field_id':'order_number','answer_sha256':'a'*64,'excluded_refs':[first]}
    found=find_alternatives(tmp_path,{}, {'fields':fields},{},receipt)
    assert found['origin']=='existing_ranked_alternatives'
    returned={'decision':'rejected','sha256':receipt['answer_sha256']}
    choice={'roles':{'it':{'order_number':returned}},'consensus':{}}
    shown=replacement_fields(tmp_path,fields,choice)
    assert shown[0]['refinement_status']=='ready'
    assert [opt['ref_id'] for opt in shown[0]['alternatives']]==[second]
    assert choice['roles']['it']['order_number']['decision']=='rejected' and choice['consensus']=={}


def choose(p,t,d,role,field,ref,decision='accepted',key=None):
    return p.answer(t['id'],dict(candidate_sha256=d['candidate']['sha256'],field_id=field,
        ref_id=ref,decision=decision,notes='SYSTEM_TEST_SYNTHETIC',
        idempotency_key=key or role+field),{'role':role,'reviewer':'Synthetic '+role})


def test_both_roles_see_all_columns_and_independent_persisted_choices(tmp_path):
    p,t,d=prepared(tmp_path)
    assert {o['name'] for o in d['candidate']['column_options']}=={'Code','Org','Amount'}
    assert p.detail(t['id'],'finance')['candidate']['column_options']==d['candidate']['column_options']
    ref=next(o['ref_id'] for o in d['candidate']['column_options'] if o['name']=='Code')
    receipt=choose(p,t,d,'it','order_number',ref)
    assert receipt['id']
    again=Portal(config(tmp_path)).detail(t['id'],'finance')
    assert again['field_selection']['roles']['it']['order_number']['selection']['ref_id']==ref
    assert not again['field_selection']['complete']
    assert not again['confirmation']['approved_scopes']['finance']


def test_forged_field_or_column_and_idempotency_conflicts_rejected(tmp_path):
    p,t,d=prepared(tmp_path)
    with pytest.raises(ValueError):choose(p,t,d,'it','missing','invented')
    with pytest.raises(ValueError):choose(p,t,d,'it','amount','schema:u9:column:dbo.Orders.Secret')
    ref=next(o['ref_id'] for o in d['candidate']['column_options'] if o['name']=='Amount')
    a=choose(p,t,d,'it','amount',ref,key='same');assert choose(p,t,d,'it','amount',ref,key='same')==a
    with pytest.raises(ValueError):choose(p,t,d,'it','order_number',ref,key='same')


def test_conflicting_role_choices_cannot_apply_or_generate(tmp_path):
    p,t,d=prepared(tmp_path)
    refs={o['name']:o['ref_id'] for o in d['candidate']['column_options']}
    for role in ['finance','it']:
        choose(p,t,d,role,'order_number',refs['Code'])
        choose(p,t,d,role,'amount',refs['Amount'] if role=='it' else refs['Org'])
    result=p.detail(t['id'],'it')['field_selection']
    assert result['conflicts']==['amount'] and not result['complete']
    with pytest.raises(ValueError):p.enqueue(t['id'],'generate','o')


def test_no_match_is_saved_without_approving_field(tmp_path):
    p,t,d=prepared(tmp_path)
    choose(p,t,d,'finance','amount',None,'needs_explanation')
    result=p.detail(t['id'],'finance')['field_selection']
    assert result['roles']['finance']['amount']['decision']=='needs_explanation'
    assert not result['complete']


def test_none_correct_returns_candidate_and_survives_restart_and_revision(tmp_path):
    p,t,d=prepared(tmp_path)
    choose(p,t,d,'finance','amount',None,'rejected')
    assert p.detail(t['id'],'it')['status']=='candidate_returned'
    assert p.detail(t['id'],'it')['field_selection']['returned_fields']==['amount']
    assert Portal(config(tmp_path)).list_tasks()[0]['status']=='candidate_returned'
    with pytest.raises(ValueError):p.enqueue(t['id'],'generate','o')
    with pytest.raises(ValueError):p.enqueue(t['id'],'prepare','o')
    child=p.create({**request(),'parent_id':t['id'],'idempotency_key':'returned-revision'},'o')
    newer=p.detail(child['id'],'it')
    assert newer['candidate'] is None
    assert any('rejected' in text for text in newer['requirement']['unknowns'])
    assert len(p.detail(t['id'],'it')['confirmation']['answers'])==1


def test_rejected_choice_can_be_corrected_without_erasing_history(tmp_path):
    p,t,d=prepared(tmp_path)
    choose(p,t,d,'it','amount',None,'rejected')
    assert p.detail(t['id'],'it')['status']=='candidate_returned'
    ref=next(o['ref_id'] for o in d['candidate']['column_options'] if o['name']=='Amount')
    choose(p,t,d,'it','amount',ref,key='corrected-choice')
    out=p.detail(t['id'],'it')
    assert out['status']!='candidate_returned'
    assert not out['field_selection']['returned_fields']
    assert len(out['confirmation']['answers'])==2


def test_return_after_queueing_stops_worker_before_model_or_query(tmp_path,monkeypatch):
    p,t,d=prepared(tmp_path)
    refs={o['name']:o['ref_id'] for o in d['candidate']['column_options']}
    for role in ['finance','it']:
        for field,name in [('order_number','Code'),('amount','Amount')]:
            choose(p,t,d,role,field,refs[name])
    p.enqueue(t['id'],'prepare','o');wait(p);d=p.detail(t['id'],'it')
    for role in ['finance','it']:
        p.answer(t['id'],dict(candidate_sha256=d['candidate']['sha256'],decision='accepted',
            notes='SYSTEM_TEST_SYNTHETIC',idempotency_key='approve-'+role),{'role':role,'reviewer':'Synthetic '+role})
    p.enqueue(t['id'],'generate','o')
    choose(p,t,d,'finance','amount',None,'rejected',key='late-return')
    from report_agent.requirements.demo import SyntheticModel
    monkeypatch.setattr(SyntheticModel,'invoke',lambda *a:pytest.fail('returned candidate must not call model'))
    assert p.process_next()
    assert p.detail(t['id'],'it')['status']=='candidate_returned'
    assert p.store.get(t['id'])['status']=='candidate_returned'


def test_choices_are_applied_to_plan_then_separately_confirmed_before_html(tmp_path):
    p,t,d=prepared(tmp_path)
    refs={o['name']:o['ref_id'] for o in d['candidate']['column_options']}
    for role in ['finance','it']:
        for field,name in [('order_number','Code'),('amount','Amount')]:
            choose(p,t,d,role,field,refs[name])
    before=d['candidate']['sha256']
    p.enqueue(t['id'],'prepare','o');wait(p)
    current=p.detail(t['id'],'it')
    assert current['candidate']['selected_fields']=={'order_number':refs['Code'],'amount':refs['Amount']}
    assert current['candidate']['sha256']!=before
    assert current['field_selection']['complete']
    assert not any('report' in v for v in current['confirmation']['approved_scopes'].values())
    with pytest.raises(ValueError):p.enqueue(t['id'],'generate','o')
    for role in ['finance','it']:
        p.answer(t['id'],dict(candidate_sha256=current['candidate']['sha256'],decision='accepted',
            notes='SYSTEM_TEST_SYNTHETIC plan accepted',idempotency_key='plan-'+role),
            {'role':role,'reviewer':'Synthetic '+role})
    p.enqueue(t['id'],'generate','o');wait(p)
    out=p.detail(t['id'],'it');assert out['status']=='html_ready'
    assert b'DEMO-001' in p.report_file(t['id'],'index.html')[0]
    directory=Path(p.store.get(t['id'])['data']['directory'])
    import sqlite3
    with sqlite3.connect(directory/'answers.sqlite') as db:
        assert db.execute('SELECT count(*) FROM requirement_answers').fetchone()[0]==6
