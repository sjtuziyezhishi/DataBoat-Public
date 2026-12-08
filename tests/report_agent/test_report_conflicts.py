import pytest

from report_agent.portal.report_conflicts import build_report_conflicts, apply_conflict_decisions


def test_conflict_alternatives_are_bound_to_saved_source_and_require_a_decision():
    ref='schema:u9:column:dbo.Cost.Balance'
    alternate='schema:u9:column:dbo.Issue.Amount'
    requirement={'fields':[{'id':'cost','label':'金额'}]}
    selection={'consensus':{'cost':ref},'sha256':'fields-v1'}
    recipe={'columns':{'金额':{'ref_id':alternate,'type':'decimal'}},
            'sql':'SELECT i.Amount AS [金额], i.ID AS row_identity, c.Balance AS chosen_period FROM T i'}
    book={'conflicts':{ref:{'summary':'成本按照会计期与成本要素分多笔',
        'facts':['账簿、期间和订单决定金额归属'],
        'options':[{'id':'issue','label':'改用领料金额','effect':'显示物理列 Amount',
                    'action':{'kind':'alternative','ref_id':alternate}},
                   {'id':'period','label':'按选定期间','effect':'每个订单显示一次',
                    'action':{'kind':'projection','projection':'chosen_period','type':'decimal'}},
                   {'id':'skip','label':'暂时留空','effect':'其他列照常生成','action':{'kind':'leave_blank'}}]}}}
    (conflict,)=build_report_conflicts(book,recipe,requirement,selection['consensus'])
    assert conflict['source']==ref
    skipped=apply_conflict_decisions([conflict],{})
    assert skipped=={}
    used=apply_conflict_decisions([conflict],{conflict['id']:'issue'})
    assert used['cost']['action']=={'kind':'alternative','ref_id':alternate}
    assert selection['consensus']['cost']==ref
    with pytest.raises(ValueError):
        apply_conflict_decisions([conflict],{conflict['id']:'arbitrary_sql'})
    assert build_report_conflicts(book,recipe,requirement,{'cost':alternate})==[]


def test_resolving_a_conflict_versions_the_job_and_preserves_field_annotations(tmp_path,monkeypatch):
    from report_agent.portal.core import Portal
    from report_agent.requirements.contracts import artifact_hash
    from report_agent.requirements.workflow import _write
    from tests.report_agent.test_html_portal import config,request,wait

    portal=Portal(config(tmp_path))
    portal.config['workflow_mode']='excel_it'
    task=portal.create(request(),'tester')
    task_id=task['id']
    portal.enqueue(task_id,'prepare','tester')
    wait(portal)
    stored=portal.store.get(task_id)
    _,root=portal._paths(stored)
    candidate=portal._candidate(stored)
    candidate['review_roles']=['it']
    candidate['sha256']=artifact_hash(candidate)
    _write(root/'candidate.json',candidate)
    for field,col in [('order_number','Code'),('amount','Amount')]:
        portal.answer(task_id,{'candidate_sha256':candidate['sha256'],'field_id':field,
            'decision':'accepted','ref_id':'schema:u9:column:dbo.Orders.'+col,'notes':'',
            'idempotency_key':'field-'+field},{'role':'it','reviewer':'Tester'})
    _write(root/'status.json',{'state':'html_ready','bundle_sha256':'bundle-v1'})
    conflict={'id':'conflict-1','field_id':'amount','label':'Amount','source':'schema:u9:column:dbo.Orders.Amount',
              'summary':'Two accounting conventions','facts':[],
              'options':[{'id':'balance','label':'Balance','effect':'By order'}]}

    def context(task,candidate,selection,requirement,job):
        choices,version=portal.store.report_conflict_state(task['id'],candidate['sha256'],selection['sha256'])
        return None,None,[conflict],choices,version

    monkeypatch.setattr(portal,'_report_conflict_context',context)
    before=portal.detail(task_id,'it')
    assert before['report_conflicts'][0]['choice_id'] is None
    selection=before['field_selection']
    body={'candidate_sha256':candidate['sha256'],'selection_sha256':selection['sha256'],
          'bundle_sha256':'bundle-v1','conflict_id':conflict['id'],
          'option_id':'balance','idempotency_key':'decision-1'}
    assert not portal.resolve_report_conflict(task_id,{**body,'bundle_sha256':'older'},'tester')['saved']
    assert not portal.resolve_report_conflict(task_id,{**body,'option_id':'unregistered'},'tester')['saved']
    result=portal.resolve_report_conflict(task_id,body,'tester')
    assert result['saved'] and result['queued'] and result['new_job']
    after=portal.detail(task_id,'it')
    assert after['report_conflicts'][0]['choice_id']=='balance'
    assert after['field_selection']==selection
    assert portal.enqueue(task_id,'generate','tester')['job_id']==result['job_id']
