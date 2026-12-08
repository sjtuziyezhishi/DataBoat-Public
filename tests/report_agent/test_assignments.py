import pytest
from report_agent.portal.assignments import Assignments
from report_agent.portal.core import Portal
from tests.report_agent.test_html_portal import config,request,wait


def test_personal_delivery_permissions_history_and_recovery(tmp_path):
    cfg=config(tmp_path);cfg['accounts']={'Finance-A':{'reviewer':'Finance-A','role':'operator','personal':True},'IT-A':{'reviewer':'IT-A','role':'it','personal':True},'other':{'reviewer':'Other','role':'it','personal':True}}
    p=Portal(cfg);t=p.create(request(),'Finance-A');p.enqueue(t['id'],'prepare','Finance-A');wait(p)
    c=p.detail(t['id'],'it')['candidate'];a=Assignments(p.store,cfg['accounts'])
    body=dict(action='create',assignee='IT-A',task_id=t['id'],candidate_sha256=c['sha256'],context='金额字段',text='请检查币种',idempotency_key='create-1')
    saved=a.act('Finance-A',body,p);issue=saved['issue_id']
    assert a.act('Finance-A',body,p)==saved
    assert len(a.inbox('IT-A'))==1 and a.inbox('other')==[]
    with pytest.raises(ValueError):a.act('other',dict(action='reply',issue_id=issue,text='spoof',idempotency_key='x'),p)
    with pytest.raises(ValueError):a.act('IT-A',dict(action='close',issue_id=issue,idempotency_key='x'),p)
    a.act('Finance-A',dict(action='remind',issue_id=issue,text='请处理',idempotency_key='remind'),p)
    a.act('IT-A',dict(action='reply',issue_id=issue,text='Checked source currency',idempotency_key='reply'),p)
    assert a.inbox('Finance-A')[0]['state']=='replied'
    assert len(a.inbox('IT-A')[0]['events'])==3
    a.act('Finance-A',dict(action='close',issue_id=issue,idempotency_key='close'),p)
    assert Assignments(Portal(cfg).store,cfg['accounts']).inbox('IT-A')[0]['state']=='closed'
    assert not p.detail(t['id'],'it')['confirmation']['approved_scopes']['it']
    with pytest.raises(ValueError):a.act('Finance-A',{**body,'text':'different'},p)
