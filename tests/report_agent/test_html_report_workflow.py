import json
from pathlib import Path

import pytest

from report_agent.requirements.contracts import artifact_hash
from report_agent.requirements.confirmation import ConfirmationStore
from report_agent.requirements.workflow import run_job


def write(path, data):
    path.write_text(json.dumps(data), encoding='utf8')
    return str(path)


@pytest.fixture
def job(tmp_path):
    requirement = {'schema_version':1,'report_id':'sample','revision_id':'r1',
                   'grain':'order','fields':[{'id':'order_number','label':'订单号','meaning':'编号'}],
                   'scope':{'organization':{'state':'confirmed','value':'demo'}},
                   'parameters':[{'name':'org','type':'text'}],'metrics':[]}
    contract = {'source_id':'synthetic','database':'demo',
                'resources':[{'database':'demo','schema':'dbo','table':'Orders',
                              'source_sha256':'a'*64,'provenance':'synthetic',
                              'columns':[{'name':'Code','type':'nvarchar'},{'name':'Org','type':'nvarchar'}]}],
                'source_expression':'dbo.Orders AS o',
                'columns':[{'name':'order_number','type':'text'}],
                'projection_expressions':{'order_number':'o.Code'},
                'required_predicates':['o.Org = @org'], 'required_joins':[],
                'parameters':{'org':{'type':'text'}}, 'order_by':[], 'distinct':False,'business_top':None}
    candidate = {'schema_version':1,'report_id':'sample','revision_id':'r1',
                 'requirement_sha256':artifact_hash(requirement),'fields':[],
                 'query_contract':contract,'parameter_values':{'org':'demo'},'scope_bindings':{'org':'organization'},
                 'questions':[{'question_id':'report-finance','revision':1,'role':'finance','scope':'report','text':'业务口径'},
                              {'question_id':'report-it','revision':1,'role':'it','scope':'report','text':'取数路径'}]}
    candidate['sha256'] = artifact_hash(candidate)
    job = {'requirement':write(tmp_path/'requirement.json',requirement),
           'candidate':write(tmp_path/'candidate.json',candidate),
           'confirmation_db':str(tmp_path/'answers.sqlite'), 'output':str(tmp_path/'output'),
           'parameters':{'org':'demo'}, 'max_rows':10,
           'presentation':{'title':'Synthetic demo', 'columns':[{'name':'order_number','label':'订单号'}], 'charts':[]}}
    write(tmp_path/'job.json',job)
    return tmp_path/'job.json'


def approve(job):
    j=json.loads(job.read_text());c=json.loads(Path(j['candidate']).read_text())
    store=ConfirmationStore(j['confirmation_db'])
    for role in ['finance','it']:
        store.append_answer('sample','r1',c['requirement_sha256'],c['sha256'],
                            'report-'+role,1,role,'test reviewer','accepted','synthetic', ['report'],role)


class Model:
    calls=0

    def invoke(self,*args):
        from types import SimpleNamespace
        from report_agent.domain.artifacts import ModelUsage
        self.calls+=1
        return SimpleNamespace(data={'sql':'SELECT o.Code AS order_number FROM dbo.Orders o WHERE o.Org = @org',
                                     'pending':[],'implemented_field_ids':['order_number']},
                               usage=ModelUsage('requirements_sql',10,5,'test'))


def test_waiting_confirmation_outputs_no_data_html_without_calling_model(job):
    model=Model()
    result=run_job(job,stage='all',client=model,fetch=lambda *a: pytest.fail('must not fetch'))
    assert result['state']=='awaiting_confirmation'
    assert model.calls==0
    assert Path(result['html']).exists()


def test_known_planning_rejection_is_preserved_and_not_replayed(job,monkeypatch):
    from report_agent.requirements import workflow
    j=json.loads(job.read_text());p=Path(j['candidate']);c=json.loads(p.read_text())
    c.pop('query_contract');c['sha256']=artifact_hash(c);write(p,c)
    j['runtime']=write(job.parent/'runtime.json',{});write(job,j)
    calls=[]
    def reject(*args):
        calls.append(1);raise ValueError('specific private validation reason')
    monkeypatch.setattr(workflow,'propose_query_contract',reject)
    for _ in range(2):
        result=run_job(job,client=Model(),fetch=lambda *a:pytest.fail('must not fetch'))
        assert result['state']=='planning_rejected'
    assert calls==[1]
    attempt=next(Path(j['output']).glob('**/planning-*.attempt.json'))
    assert json.loads(attempt.read_text())['reason']=='specific private validation reason'
    assert 'specific private' not in Path(result['html']).read_text(encoding='utf8')


def test_confirmed_flow_is_resumable_and_render_does_not_repeat_execution(job):
    approve(job);model=Model();calls=[]
    def fetch(sql,limit):
        calls.append(sql)
        return [{'order_number':'ORD-1'}]
    result=run_job(job,stage='all',client=model,fetch=fetch)
    assert result['state']=='html_ready'
    assert result['delivery_scope']=='full'
    second=run_job(job,stage='all',client=model,fetch=fetch)
    assert second['state']=='html_ready'
    assert model.calls==1 and len(calls)==1
    assert Path(result['html']).exists()


def test_candidate_tampering_fails_before_model(job):
    approve(job);j=json.loads(job.read_text());p=Path(j['candidate']);c=json.loads(p.read_text())
    c['query_contract']['required_predicates']=[];write(p,c)
    with pytest.raises(ValueError,match='fingerprint'):
        run_job(job,stage='all',client=Model())


def test_unknown_execution_not_automatically_replayed(job):
    approve(job);model=Model();calls=[]
    def fail(*args):
        calls.append(1);raise TimeoutError('no response')
    first=run_job(job,stage='all',client=model,fetch=fail)
    assert first['state']=='unknown_execution'
    second=run_job(job,stage='all',client=model,fetch=fail)
    assert second['state']=='unknown_execution'
    assert len(calls)==1 and model.calls==1


def test_live_requires_private_runtime_and_no_live_defaults_to_wait(job):
    approve(job)
    with pytest.raises(ValueError,match='live'):
        run_job(job,stage='generate')


def test_new_revision_never_inherits_approval(job):
    approve(job);j=json.loads(job.read_text());p=Path(j['requirement']);r=json.loads(p.read_text())
    r['revision_id']='r2';write(p,r)
    with pytest.raises(ValueError):
        run_job(job,stage='all',client=Model())


def test_changed_business_parameter_needs_new_confirmation(job):
    approve(job);j=json.loads(job.read_text());j['parameters']['org']='other';write(job,j)
    with pytest.raises(ValueError,match='parameter'):
        run_job(job,client=Model())


def test_approved_parameter_still_cannot_contradict_declared_scope(job):
    j=json.loads(job.read_text());p=Path(j['candidate']);c=json.loads(p.read_text())
    j['parameters']['org']='OTHER';c['parameter_values']['org']='OTHER'
    c['sha256']=artifact_hash(c);write(p,c);write(job,j);approve(job)
    with pytest.raises(ValueError,match='scope'):
        run_job(job,client=Model())


def test_internally_valid_but_foreign_bundle_rejected(job):
    from report_agent.presentation import render_report
    approve(job)
    first=run_job(job,client=Model(),fetch=lambda *a:[{'order_number':'A'}])
    output=Path(first['html']).parent
    render_report({'title':'FOREIGN','columns':[{'name':'other','label':'other'}]},None,output)
    with pytest.raises(ValueError):
        run_job(job,stage='render')


def test_resume_repairs_result_pointer_without_repeating_execution(job):
    approve(job);model=Model();calls=[]
    def fetch(*args):
        calls.append(1);return [{'order_number':'A'}]
    first=run_job(job,client=model,fetch=fetch)
    j=json.loads(job.read_text());pointer=Path(j['output'])/'sample/r1/latest-result.json'
    pointer.unlink()
    run_job(job,client=model,fetch=fetch)
    result=run_job(job,stage='render')
    assert result['delivery_scope']=='full'
    assert len(calls)==1 and model.calls==1


def test_changed_cached_bundle_manifest_is_not_trusted(job):
    approve(job)
    first=run_job(job,client=Model(),fetch=lambda *a:[{'order_number':'A'}])
    manifest=Path(first['html']).parent/'manifest.json'
    value=json.loads(manifest.read_text());value['artifacts']={}
    write(manifest,value)
    with pytest.raises(ValueError):
        run_job(job,stage='render')


@pytest.mark.parametrize('changed_identity',[False,True])
def test_live_source_uses_exact_selected_resource_subset_and_pinned_identity(job,monkeypatch,changed_identity):
    from report_agent.requirements import workflow
    j=json.loads(job.read_text());p=Path(j['candidate']);c=json.loads(p.read_text())
    identity={'profile_id':'synthetic-profile','expected_address':'synthetic-endpoint'}
    c['query_contract']['source_identity']=identity
    c['query_contract']['source_identity_sha256']=artifact_hash(identity)
    c['sha256']=artifact_hash(c);write(p,c)
    runtime={**c['query_contract'], **identity,'profiles_file':'never-opened',
             'resources':c['query_contract']['resources']+[{**c['query_contract']['resources'][0],'table':'Unused'}]}
    if changed_identity:runtime['expected_address']='changed-endpoint'
    runtime_path=job.parent/'runtime.json';write(runtime_path,runtime)
    j['runtime']=str(runtime_path);write(job,j);approve(job)
    calls=[]
    def factory(config):
        calls.append(1)
        return lambda *a:[{'order_number':'A'}]
    monkeypatch.setattr(workflow,'native_fetcher',factory)
    if changed_identity:
        with pytest.raises(ValueError,match='identity'):
            run_job(job,live=True,client=Model())
        assert calls==[]
    else:
        assert run_job(job,live=True,client=Model())['state']=='html_ready'
        assert calls==[1]
