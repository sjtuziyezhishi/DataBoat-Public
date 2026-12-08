from report_agent.portal.core import Portal
from tests.report_agent.test_html_portal import config,request,wait
from tests.report_agent.test_portal_field_selection import choose


def test_all_fields_complete_notice_is_based_on_saved_choices(tmp_path):
    cfg=config(tmp_path);cfg['workflow_mode']='excel_it';p=Portal(cfg)
    t=p.create(request(),'user');p.enqueue(t['id'],'prepare','user');wait(p)
    d=p.detail(t['id'],'it');refs={o['name']:o['ref_id'] for o in d['candidate']['column_options']}
    assert not any(e['kind']=='fields_complete' for e in p.notifications())
    choose(p,t,d,'it','order_number',refs['Code'],key='first')
    assert not any(e['kind']=='fields_complete' for e in p.notifications())
    choose(p,t,d,'it','amount',refs['Amount'],key='second')
    assert sum(e['kind']=='fields_complete' for e in p.notifications())==1
    assert Portal(cfg).notifications()==p.notifications()
    choose(p,t,d,'it','amount',None,'rejected',key='reject-after-complete')
    assert not any(e['kind']=='fields_complete' for e in p.notifications())


def test_persistent_events_and_feedback_are_visible_without_replaying_work(tmp_path):
    cfg=config(tmp_path);p=Portal(cfg);t=p.create(request(),'o');p.enqueue(t['id'],'prepare','o');wait(p)
    d=p.detail(t['id'],'it');choose(p,t,d,'it','amount',None,'rejected')
    events=p.notifications()
    assert any(e['kind']=='feedback_returned' for e in events)
    assert any(e['kind']=='job_finished' for e in events)
    assert len({e['id'] for e in events})==len(events)
    restored=Portal(cfg)
    assert restored.notifications()==events
    assert not restored.process_next()
    assert all('notes' not in e and 'sql' not in e for e in events)


def test_failure_is_not_announced_as_success_and_is_durable(tmp_path):
    cfg=config(tmp_path)
    def fail(*args):raise RuntimeError('private diagnostic')
    p=Portal(cfg,runner=fail);t=p.create(request(),'o');p.enqueue(t['id'],'prepare','o');wait(p)
    events=Portal(cfg).notifications()
    assert any(e['kind']=='job_failed' for e in events)
    assert not any(e['kind']=='html_ready' for e in events)
    assert 'private diagnostic' not in str(events)


def test_feedback_reaches_next_version_and_it_can_generate_again(tmp_path):
    p=Portal(config(tmp_path))
    def generate(t):
        p.enqueue(t['id'],'prepare','o');wait(p);d=p.detail(t['id'],'it')
        refs={o['name']:o['ref_id'] for o in d['candidate']['column_options']}
        for role in ['finance','it']:
            for field,name in [('order_number','Code'),('amount','Amount')]:
                choose(p,t,d,role,field,refs[name],key=t['id']+role+field)
        p.enqueue(t['id'],'prepare','o');wait(p);d=p.detail(t['id'],'it')
        for role in ['finance','it']:
            p.answer(t['id'],dict(candidate_sha256=d['candidate']['sha256'],decision='accepted',
                notes='SYSTEM_TEST_SYNTHETIC',idempotency_key=t['id']+role),{'role':role,'reviewer':'Synthetic '+role})
        p.enqueue(t['id'],'generate','o');wait(p)
        return p.detail(t['id'],'it')
    t=p.create(request(),'o');d=generate(t)
    p.final_review(t['id'],dict(bundle_sha256=d['bundle_sha256'],decision='rejected',
        notes='SYSTEM_TEST_SYNTHETIC revise title',idempotency_key='feedback'),{'role':'finance','reviewer':'Synthetic F'})
    child=p.create({**request(),'title':'Revised synthetic report','parent_id':t['id'],'idempotency_key':'revision'},'o')
    assert any('revise title' in s for s in p.detail(child['id'],'it')['requirement']['unknowns'])
    assert p.detail(child['id'],'it')['confirmation'] is None
    out=generate(child);assert out['status']=='html_ready'
    assert b'Revised synthetic report' in p.report_file(child['id'],'index.html')[0]
    assert p.detail(t['id'],'it')['final_reviews'][0]['decision']=='rejected'
    assert sum(e['kind']=='html_ready' for e in p.notifications())==2
