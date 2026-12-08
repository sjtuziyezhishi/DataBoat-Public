import json
from pathlib import Path
import pytest
from report_agent.requirements.demo import build_demo
from report_agent.requirements.preview import preview_candidate
from report_agent.requirements.contracts import artifact_hash


def setup(tmp_path):
    root=tmp_path/'demo';result=build_demo(root,approve=True)
    candidate=json.loads(Path(result['candidate']).read_text(encoding='utf8'))
    requirement=json.loads((root/'requirement.json').read_text(encoding='utf8'))
    runtime=json.loads((root/'runtime.json').read_text(encoding='utf8'))
    return candidate,requirement,runtime,Path(result['candidate']).parent


def test_readonly_preview_is_bounded_cached_and_not_final_approval(tmp_path):
    c,q,r,root=setup(tmp_path);calls=[]
    def fetch(sql,limit):
        calls.append((sql,limit));return [{'order_number':'DEMO','amount':'12.34'}]
    result=preview_candidate(c,q,r,{'org':'DEMO'},root,fetch=fetch)
    assert result['sample_limit']==20 and result['snapshot']['rows']==[['DEMO','12.34']]
    assert result['automatic_approval'] is False and calls[0][1]==21
    assert preview_candidate(c,q,r,{'org':'DEMO'},root,fetch=fetch)==result
    assert len(calls)==1


def test_unresolved_or_changed_scope_never_queries(tmp_path):
    c,q,r,root=setup(tmp_path);calls=[]
    c['planning_pending']=['Unknown join'];c['sha256']=artifact_hash(c)
    with pytest.raises(ValueError):preview_candidate(c,q,r,{'org':'DEMO'},root,fetch=lambda *a:calls.append(a))
    assert calls==[]


def test_missing_contract_is_reported_as_planning_failure_without_query(tmp_path):
    c,q,r,root=setup(tmp_path);c.pop('query_contract',None);c['sha256']=artifact_hash(c);calls=[]
    with pytest.raises(ValueError,match='No validated query contract'):
        preview_candidate(c,q,r,{'org':'DEMO'},root,fetch=lambda *a:calls.append(a))
    assert calls==[]


def test_timeout_recovery_is_one_smaller_real_query_not_fake_rows(tmp_path,monkeypatch):
    from report_agent.requirements.preview import preview_with_timeout_recovery
    calls=[]
    def sample(*args,**kwargs):
        calls.append(kwargs['scope_policy'])
        if len(calls)==1:raise Exception('HYT00','timeout')
        return {'snapshot':{'rows':[['REAL']]},'sample_limit':1}
    monkeypatch.setattr('report_agent.requirements.preview.preview_candidate',sample)
    result=preview_with_timeout_recovery({'sha256':'a'*64}, {}, {}, {},tmp_path,scope_policy={'table':'registered'})
    assert len(calls)==2 and calls[1]['max_rows']==1 and result['snapshot']['rows']==[['REAL']]
    assert result['performance_recovery']['original_attempt_retained'] is True


def test_non_timeout_failure_never_triggers_smaller_query(tmp_path,monkeypatch):
    from report_agent.requirements.preview import preview_with_timeout_recovery
    calls=[]
    def sample(*args,**kwargs):calls.append(1);raise ValueError('bad contract')
    monkeypatch.setattr('report_agent.requirements.preview.preview_candidate',sample)
    with pytest.raises(ValueError):preview_with_timeout_recovery({'sha256':'a'*64}, {}, {}, {},tmp_path,scope_policy={'table':'registered'})
    assert len(calls)==1


def test_reopening_recorded_timeout_does_not_replay_large_query(tmp_path,monkeypatch):
    from report_agent.requirements.preview import preview_with_timeout_recovery,preview_path
    candidate={'sha256':'b'*64};policy={'table':'registered'};calls=[]
    preview_path(tmp_path,candidate,policy).with_suffix('.attempt.json').write_text(json.dumps({'state':'unknown','candidate_sha256':candidate['sha256'],'sqlstate':'HYT00'}))
    def sample(*args,**kwargs):calls.append(kwargs['scope_policy']['max_rows']);return {'snapshot':{'rows':[['REAL']]}}
    monkeypatch.setattr('report_agent.requirements.preview.preview_candidate',sample)
    result=preview_with_timeout_recovery(candidate,{}, {}, {},tmp_path,scope_policy=policy)
    assert calls==[1] and result['performance_recovery']['original_attempt_retained']


def test_failed_preview_is_not_silently_replayed(tmp_path):
    c,q,r,root=setup(tmp_path);calls=[]
    def fetch(*args):calls.append(1);raise RuntimeError('test interrupted')
    with pytest.raises(RuntimeError):preview_candidate(c,q,r,{'org':'DEMO'},root,fetch=fetch)
    with pytest.raises(ValueError,match='uncertain'):preview_candidate(c,q,r,{'org':'DEMO'},root,fetch=fetch)
    assert len(calls)==1


def test_scoped_raw_preview_can_show_rows_with_semantic_warnings(tmp_path):
    c,q,r,root=setup(tmp_path);c['planning_pending']=['Business grain not yet approved'];c['sha256']=artifact_hash(c)
    policy={'table':'demo.dbo.Orders','column':'Org','parameter':'org','scope':'organization'}
    calls=[]
    def fetch(sql,limit):calls.append(sql);return [{'order_number':'A','amount':'1'}]
    result=preview_candidate(c,q,r,{'org':'DEMO'},root,fetch=fetch,scope_policy=policy)
    assert result['warnings']==c['planning_pending'] and result['automatic_approval'] is False
    assert 'DEMO' in calls[0] and 'Org' in calls[0]
    policy['table']='demo.dbo.Other'
    with pytest.raises(ValueError):preview_candidate(c,q,r,{'org':'DEMO'},root,fetch=fetch,scope_policy=policy)
