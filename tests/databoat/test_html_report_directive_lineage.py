"""Report directive intake with frozen JSON and in-memory stores, no live model/DB."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3
_SQLITE_CONNECT=sqlite3.connect

import pytest

from report_agent.requirements.contracts import artifact_hash
from report_agent.requirements.confirmation import _sha
from tests.report_agent.test_approved_formula_projection import formula_inputs
from tests.databoat.test_html_feedback_lineage import _MemoryTasks


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf8')


def answer(requirement, candidate, notes='Express this selected amount in yuan by multiplying by 10000.', *, runtime=None):
    original=deepcopy(candidate)
    payload=dict(report_id=requirement['report_id'],revision_id=requirement['revision_id'],
        requirement_sha256=artifact_hash(requirement),candidate_sha256=candidate['sha256'],
        question_id='field-amount-it',question_revision=1,role='it',reviewer='PRIVATE PERSON',
        decision='accepted',notes=notes,scope=['field:amount'],idempotency_key='synthetic-guidance',
        selection={'field_id':'amount','ref_id':candidate['selected_fields']['amount']})
    record=dict(payload,id=1,created_at='2026-11-26T00:00:00+00:00',sha256=_sha(payload))
    from report_agent.requirements.report_directives import runtime_projection
    context=dict(version=1,answer_sha256=record['sha256'],candidate=original,
                 runtime=runtime_projection(runtime or formula_inputs.__wrapped__()[2]))
    context['sha256']=artifact_hash(context)
    candidate.setdefault('field_directive_contexts',{})[record['sha256']]=context
    return record


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    def no_db(*args, **kwargs):
        raise AssertionError('No database access in directive intake tests')
    monkeypatch.setattr(sqlite3, 'connect', no_db)
    requirement,candidate,runtime,plan=deepcopy(formula_inputs.__wrapped__())
    for key in ('knowledge_entries','knowledge_context','knowledge_retrieval_context','knowledge_scope_bindings'):
        candidate.pop(key,None)
    candidate.update(index_hash='7'*64,source_hashes={'synthetic':'8'*64},parameter_values={},scope_bindings={},
        fields=[{'field_id':'amount','status':'selected','alternatives':[]}],review_roles=['it'],
        questions=[{'question_id':'report-it','revision':1,'role':'it','scope':'report','text':'Confirm this plan'}])
    candidate['sha256']=artifact_hash(candidate)
    return requirement,candidate,runtime,plan,tmp_path


def refresh(values, **job_extra):
    from report_agent.requirements import workflow
    assert hasattr(workflow,'_refresh_report_directives'), 'Formal workflow directive intake is missing'
    requirement,candidate,runtime,_,root=values
    write(root/'runtime.json',runtime)
    write(root/'candidate.json',candidate)
    job={'runtime':'runtime.json',**job_extra}
    return workflow._refresh_report_directives(job,lambda key:(root/job[key]).resolve(),root,
        requirement,candidate,root/'candidate.json')


def test_workflow_binds_accepted_notes_and_preserves_private_source_without_model_identity(inputs):
    from report_agent.requirements.generation import compile_query_contract, _candidate_view
    requirement,candidate,runtime,plan,_=inputs
    candidate['field_selection_evidence']=[answer(requirement,candidate)]
    candidate['sha256']=artifact_hash(candidate)
    bound=refresh(inputs)
    assert bound.get('report_field_directives')
    result=compile_query_contract(requirement,bound,runtime,plan)
    assert result['semantic_status']=='pending' and result['pending']==[]
    assert result['knowledge_usage']['automatic_business_approval'] is False
    assert not bound.get('knowledge_entries')
    visible=json.dumps(_candidate_view(bound))
    assert 'multiplying by 10000' in visible and 'PRIVATE PERSON' not in visible
    assert bound['field_selection_evidence']==candidate['field_selection_evidence']


def test_workflow_rebinding_is_idempotent_and_changed_note_archives_old_contract(inputs):
    requirement,candidate,runtime,_,root=inputs
    candidate['field_selection_evidence']=[answer(requirement,candidate)]
    candidate['sha256']=artifact_hash(candidate)
    first=refresh(inputs)
    second=refresh((requirement,first,runtime,inputs[3],root))
    assert first==second
    first['query_contract']={'synthetic_frozen':'old'}
    first['sha256']=artifact_hash(first)
    old_sha=first['sha256']
    first['field_selection_evidence']=[answer(requirement,first,'Use this amount multiplied by 100, preserving NULL.')]
    first['sha256']=artifact_hash(first)
    new=refresh((requirement,first,runtime,inputs[3],root))
    assert 'query_contract' not in new
    assert new['report_field_directives']!=second['report_field_directives']
    assert (root/'candidate-history'/f'{first["sha256"]}.json').exists()
    assert old_sha!=new['sha256']


def parent_snapshot(inputs, *, revision='r1', warning=True):
    requirement,candidate,runtime,_,_=inputs
    source=deepcopy(candidate)
    source['revision_id']=revision
    req=deepcopy(requirement);req['revision_id']=revision
    source['requirement_sha256']=artifact_hash(req);source['sha256']=artifact_hash(source)
    row={'id':1,'candidate_sha256':source['sha256'],'bundle_sha256':'b'*64,'role':'finance',
        'reviewer':'PRIVATE PERSON','warning_text':'Amount unit requires correction',
        'warning_id':artifact_hash({'warning':'Amount unit requires correction'}),
        'answer':'For this report express the selected amount in yuan by multiplying by 10000.'}
    snapshot=dict(report_id=req['report_id'],revision_id=revision,task_id='a'*32,
        candidate_sha256=source['sha256'],bundle_sha256='b'*64,automatic_approval=False,
        candidate_answers=[],final_reviews=[],submissions=[],warning_answers=[row] if warning else [])
    context=dict(version=1,requirement=req,candidate=source,runtime=runtime)
    return snapshot,context


def test_generic_workflow_accepts_explicit_pinned_legacy_parent_context(inputs):
    from report_agent.requirements.generation import compile_query_contract
    requirement,candidate,runtime,plan,root=inputs
    snapshot,context=parent_snapshot(inputs)
    requirement.update(revision_id='r2',parent_revision_id='r1')
    candidate.update(revision_id='r2',requirement_sha256=artifact_hash(requirement))
    candidate['sha256']=artifact_hash(candidate)
    write(root/'previous.json',snapshot)
    digest=hashlib.sha256((root/'previous.json').read_bytes()).hexdigest()
    context['snapshot_sha256']=digest
    write(root/'context.json',context)
    bound=refresh(inputs,previous_feedback_file='previous.json',previous_feedback_sha256=digest,
        previous_feedback_context_file='context.json',
        previous_feedback_context_sha256=hashlib.sha256((root/'context.json').read_bytes()).hexdigest())
    assert bound['report_field_directives']
    assert compile_query_contract(requirement,bound,runtime,plan)['pending']==[]
    assert json.loads((root/'previous.json').read_text(encoding='utf8'))==snapshot


def test_generic_workflow_never_guesses_missing_or_changed_legacy_context(inputs):
    requirement,candidate,_,_,root=inputs
    snapshot,context=parent_snapshot(inputs)
    requirement.update(revision_id='r2',parent_revision_id='r1')
    candidate.update(revision_id='r2',requirement_sha256=artifact_hash(requirement))
    candidate['sha256']=artifact_hash(candidate)
    write(root/'previous.json',snapshot)
    digest=hashlib.sha256((root/'previous.json').read_bytes()).hexdigest()
    unbound=refresh(inputs,previous_feedback_file='previous.json',previous_feedback_sha256=digest)
    assert not unbound.get('report_field_directives')
    context['snapshot_sha256']='0'*64
    write(root/'context.json',context)
    with pytest.raises(ValueError,match='context|snapshot|fingerprint'):
        refresh(inputs,previous_feedback_file='previous.json',previous_feedback_sha256=digest,
            previous_feedback_context_file='context.json',
            previous_feedback_context_sha256=hashlib.sha256((root/'context.json').read_bytes()).hexdigest())


def test_portal_reads_exact_historical_parent_candidate_for_legacy_context(inputs):
    from report_agent.portal.core import Portal
    assert hasattr(Portal,'_parent_directive_context'), 'Trusted parent context recovery is missing'
    requirement,candidate,runtime,_,root=inputs
    snapshot,context=parent_snapshot(inputs)
    task=dict(id='a'*32,report_id=requirement['report_id'],revision=1,data={'directory':str(root)})
    run=root/'runs'/requirement['report_id']/'r1'
    write(root/'requirement.json',context['requirement'])
    write(root/'runtime.json',runtime);write(root/'job.json',{'runtime':str(root/'runtime.json')})
    old=context['candidate'];write(run/'candidate-history'/f'{old["sha256"]}.json',old)
    changed=dict(old,private_newer_candidate=True);changed['sha256']=artifact_hash(changed)
    write(run/'candidate.json',changed)
    portal=Portal.__new__(Portal)
    recovered=portal._parent_directive_context(task,snapshot['candidate_sha256'])
    assert recovered['candidate']==old and recovered['candidate']!=changed
    assert recovered['requirement']==context['requirement']


def test_directive_fingerprint_changes_only_jobs_with_declared_directives(inputs):
    from report_agent.requirements.selected_projection import projection_guidance_context
    requirement,candidate,_,_,_=inputs
    legacy=projection_guidance_context(requirement,candidate)
    assert 'report_field_directives' not in legacy
    candidate['field_selection_evidence']=[answer(requirement,candidate)]
    candidate['sha256']=artifact_hash(candidate)
    bound=refresh(inputs)
    context=projection_guidance_context(requirement,bound)
    assert context.get('report_field_directives')==bound['report_field_directives']
    assert artifact_hash(context)!=artifact_hash(legacy)


def test_explicit_current_answer_context_file_is_shared_with_formal_cli(inputs):
    requirement,candidate,_,_,root=inputs
    candidate['field_selection_evidence']=[answer(requirement,candidate)]
    contexts=candidate.pop('field_directive_contexts')
    candidate['sha256']=artifact_hash(candidate)
    write(root/'answer-contexts.json',contexts)
    bound=refresh(inputs,report_directive_contexts_file='answer-contexts.json',
        report_directive_contexts_sha256=hashlib.sha256((root/'answer-contexts.json').read_bytes()).hexdigest())
    assert bound.get('report_field_directives')


def test_portal_answer_freezes_exact_source_context_without_changing_record(inputs,monkeypatch):
    from report_agent.portal.core import Portal
    import report_agent.portal.core as portal_module
    requirement,candidate,runtime,_,directory=inputs
    root=directory/'runs'/requirement['report_id']/'r1'
    write(directory/'requirement.json',requirement);write(root/'candidate.json',candidate)
    runtime['secret']='PRIVATE_RUNTIME_SECRET'
    write(directory/'runtime.json',runtime);write(directory/'job.json',{'runtime':str(directory/'runtime.json')})
    task=dict(id='a'*32,report_id=requirement['report_id'],revision=1,data={'directory':str(directory)})
    class FakeAnswers:
        def __init__(self,*args):pass
        def append_answer(self,*args,selection=None):
            keys=('report_id','revision_id','requirement_sha256','candidate_sha256','question_id',
                  'question_revision','role','reviewer','decision','notes','scope','idempotency_key')
            payload=dict(zip(keys,args));payload['selection']=selection
            return dict(payload,id=1,created_at='2026-11-26T00:00:00+00:00',sha256=_sha(payload))
    monkeypatch.setattr(portal_module,'ConfirmationStore',FakeAnswers)
    portal=Portal.__new__(Portal);portal.config={'workflow_mode':'excel_it'};portal.store=_MemoryTasks({task['id']:task})
    record=portal.answer(task['id'],dict(candidate_sha256=candidate['sha256'],field_id='amount',
        ref_id=candidate['selected_fields']['amount'],decision='accepted',notes='Multiply the selected Amount by 10000.',
        idempotency_key='source-capture'),{'role':'it','reviewer':'PRIVATE PERSON'})
    source=directory/'field-guidance-contexts'/(record['sha256']+'.json')
    assert source.is_file()
    context=json.loads(source.read_text(encoding='utf8'))
    assert context['candidate']['sha256']==record['candidate_sha256']==candidate['sha256']
    assert context['answer_sha256']==record['sha256']
    assert context['sha256']==artifact_hash(context)
    assert 'PRIVATE_RUNTIME_SECRET' not in source.read_text(encoding='utf8')
    assert record['sha256']==_sha({k:v for k,v in record.items() if k not in {'id','created_at','sha256'}})


def test_parent_context_projects_runtime_secrets_and_new_snapshot_keeps_three_revisions(inputs):
    from report_agent.portal.core import Portal
    from report_agent.requirements import workflow
    from report_agent.requirements.generation import _candidate_view
    requirement,candidate,runtime,plan,base=inputs
    snapshot,context=parent_snapshot(inputs)
    runtime.update(password='PRIVATE_RUNTIME_SECRET',profiles_file='/private/credential-file',
                   transport={'token':'PRIVATE_TRANSPORT_SECRET'})
    parent_dir=base/'parent';parent_run=parent_dir/'runs'/requirement['report_id']/'r1'
    write(parent_dir/'requirement.json',requirement);write(parent_run/'candidate.json',candidate)
    write(parent_dir/'runtime.json',runtime);write(parent_dir/'index.json',{})
    write(parent_dir/'job.json',{'runtime':str(parent_dir/'runtime.json')})
    parent=dict(id='a'*32,report_id=requirement['report_id'],revision=1,status='html_ready',
        data={'directory':str(parent_dir),'profile_id':'registered'})
    details={parent['id']:dict(candidate=candidate,requirement=requirement,confirmation={'answers':[]},
        warning_answers=snapshot['warning_answers'],final_reviews=[],submissions=[],bundle_sha256='b'*64)}
    portal=Portal.__new__(Portal);portal.root=base/'portal'
    portal.config={'workflow_mode':'excel_it','profiles':{'registered':dict(organization='SYNTHETIC',
        runtime=str(parent_dir/'runtime.json'),index=str(parent_dir/'index.json'))}}
    portal.store=_MemoryTasks({parent['id']:parent});portal.detail=lambda task_id,role:details[task_id]
    portal.summary=lambda task:{k:task[k] for k in ('id','report_id','revision')}
    def child_of(parent_task,key):
        created=portal.create(dict(profile_id='registered',title='Synthetic report',grain='detail',
            fields=deepcopy(requirement['fields']),parent_id=parent_task['id'],idempotency_key=key),'synthetic')
        task=portal.store.get(created['id']);directory,root=portal._paths(task)
        req=json.loads((directory/'requirement.json').read_text(encoding='utf8'))
        current=deepcopy(candidate);current.update(report_id=req['report_id'],revision_id=req['revision_id'],
            requirement_sha256=artifact_hash(req),parameter_values={'org':'SYNTHETIC'},scope_bindings={'org':'organization'})
        current['sha256']=artifact_hash(current)
        current['field_selection_evidence']=[answer(req,current,notes='')]
        current['sha256']=artifact_hash(current)
        write(root/'candidate.json',current)
        job=json.loads((directory/'job.json').read_text(encoding='utf8'))
        bound=workflow._refresh_report_directives(job,lambda name:(directory/job[name]).resolve(),root,
            req,current,root/'candidate.json')
        assert bound['report_field_directives']
        text=(directory/'previous-feedback.json').read_text(encoding='utf8')
        assert 'PRIVATE_RUNTIME_SECRET' not in text and 'PRIVATE_TRANSPORT_SECRET' not in text
        assert 'credential-file' not in text
        details[task['id']]=dict(candidate=bound,requirement=req,confirmation={'answers':[]},
            warning_answers=[],final_reviews=[],submissions=[],bundle_sha256='c'*64)
        return task,bound,directory,root
    second,bound2,directory2,root2=child_of(parent,'r2')
    frozen=(directory2/'previous-feedback.json').read_bytes()
    third,bound3,_,_=child_of(second,'r3')
    assert (directory2/'previous-feedback.json').read_bytes()==frozen
    assert bound3['report_field_directives'][0]['source']['record']['answer']==snapshot['warning_answers'][0]['answer']
    assert 'PRIVATE PERSON' not in json.dumps(_candidate_view(bound3))
    assert not (Path(third['data']['directory'])/'answers.sqlite').exists()


def test_legacy_context_sidecar_is_new_and_does_not_rewrite_snapshot(inputs):
    from report_agent.portal.core import Portal
    requirement,candidate,runtime,_,base=inputs
    snapshot,context=parent_snapshot(inputs)
    parent_dir=base/'parent';root=parent_dir/'runs'/requirement['report_id']/'r1'
    write(parent_dir/'requirement.json',context['requirement']);write(root/'candidate.json',context['candidate'])
    write(parent_dir/'runtime.json',runtime);write(parent_dir/'job.json',{'runtime':str(parent_dir/'runtime.json')})
    parent=dict(id='a'*32,report_id=requirement['report_id'],revision=1,data={'directory':str(parent_dir)})
    directory=base/'child';write(directory/'previous-feedback.json',snapshot)
    original=(directory/'previous-feedback.json').read_bytes()
    job={'previous_feedback_file':str(directory/'previous-feedback.json'),
         'previous_feedback_sha256':hashlib.sha256(original).hexdigest()}
    child=dict(id='b'*32,data={'parent_id':parent['id']})
    portal=Portal.__new__(Portal);portal.store=_MemoryTasks({parent['id']:parent})
    updated=portal._ensure_previous_directive_context(child,job,directory)
    assert (directory/'previous-feedback.json').read_bytes()==original
    assert hashlib.sha256(Path(updated['previous_feedback_context_file']).read_bytes()).hexdigest()==updated['previous_feedback_context_sha256']
    assert portal._ensure_previous_directive_context(child,updated,directory)==updated


def test_framework_resolves_relative_feedback_context_before_rewriting_job(inputs,monkeypatch):
    from core.framework import Framework
    import core.framework as framework
    requirement,_,runtime,_,base=inputs
    runtime['schema_sha256']='a'*64
    directory=base/'original';write(directory/'requirement.json',requirement);write(directory/'runtime.json',runtime)
    write(directory/'previous.json',{});write(directory/'parent-context.json',{});write(directory/'answer-contexts.json',{})
    job={'requirement':'requirement.json','runtime':'runtime.json','previous_feedback_file':'previous.json',
         'previous_feedback_context_file':'parent-context.json',
         'report_directive_contexts_file':'answer-contexts.json'}
    write(directory/'job.json',job)
    context=dict(source_id=runtime['source_id'],organization='SYNTHETIC',schema_sha256='a'*64,
                 on_date='2026-11-26',terms=['amount'],scope=['field:amount'])
    write(base/'task.json',dict(application='html_reports',job='original/job.json',knowledge_context=context))
    monkeypatch.setattr('report_agent.knowledge.migration.retrieve_migration_knowledge',lambda *a,**k:None)
    seen=[]
    def capture(path,**options):
        seen.append(json.loads(Path(path).read_text(encoding='utf8')))
        return {'synthetic':True}
    monkeypatch.setattr(framework,'run_html',capture)
    service=Framework.__new__(Framework);service.database=base/'not-opened-knowledge.sqlite';service.output=base/'dispatch'
    service.run(base/'task.json')
    assert seen[0]['previous_feedback_file']==str((directory/'previous.json').resolve())
    assert seen[0]['previous_feedback_context_file']==str((directory/'parent-context.json').resolve())
    assert seen[0]['report_directive_contexts_file']==str((directory/'answer-contexts.json').resolve())


def test_formal_workflow_prepare_and_generate_receive_same_bound_directive(inputs,monkeypatch):
    from types import SimpleNamespace
    from report_agent.requirements import workflow
    requirement,candidate,runtime,plan,base=inputs
    requirement['parameters']=[{'name':'org','type':'text'}]
    candidate.update(requirement_sha256=artifact_hash(requirement),parameter_values={'org':'SYNTHETIC'},
                     scope_bindings={'org':'organization'})
    candidate['sha256']=artifact_hash(candidate)
    candidate['field_selection_evidence']=[answer(requirement,candidate)];candidate['sha256']=artifact_hash(candidate)
    plan['predicates']=['v.OrgCode=@org']
    class FakeConfirmation:
        def __init__(self,*args):pass
        def snapshot(self,*args):
            return {'current_answers':[],'answers':[],'approved_scopes':{'it':[],'finance':[]}}
    monkeypatch.setattr(workflow,'ConfirmationStore',FakeConfirmation)
    calls=[]
    class FakePlanner:
        def invoke(self,stage,instructions,payload,schema):
            calls.append(payload)
            return SimpleNamespace(data=deepcopy(plan),usage={'input_tokens':0,'output_tokens':0})
    bound=[]
    for stage in ('prepare','generate'):
        directory=base/stage;root=directory/'runs'/requirement['report_id']/'r1'
        write(directory/'requirement.json',requirement);write(directory/'runtime.json',runtime)
        write(root/'candidate.json',candidate)
        job=dict(requirement='requirement.json',runtime='runtime.json',candidate=str(root/'candidate.json'),
            confirmation_db='answers.sqlite',output='runs',parameters={'org':'SYNTHETIC'},
            scope_bindings={'org':'organization'},workflow_mode='excel_it')
        write(directory/'job.json',job)
        result=workflow.run_job(directory/'job.json',stage=stage,client=FakePlanner())
        current=json.loads((root/'candidate.json').read_text(encoding='utf8'))
        bound.append(current['report_field_directives'])
        proposals=[json.loads(path.read_text(encoding='utf8')) for path in root.glob('planning-*.json')
                   if not path.name.endswith('.attempt.json')]
        assert proposals[0]['pending']==[] and proposals[0]['semantic_status']=='pending'
        assert result['state']=='awaiting_confirmation'
    assert bound[0]==bound[1]
    assert len(calls)==2 and all('PRIVATE PERSON' not in json.dumps(payload) for payload in calls)


@pytest.mark.parametrize('execute_fixture', [False,True], ids=['orchestration','exact-SQL'])
def test_portal_directive_can_deliver_six_real_fixture_rows_without_final_business_approval(inputs,monkeypatch,execute_fixture):
    from decimal import Decimal
    from types import SimpleNamespace
    from report_agent.portal.core import Portal
    import report_agent.portal.core as portal_module
    from report_agent.requirements import workflow
    from report_agent.requirements.preview import preview_candidate
    import report_agent.requirements.preview as previews
    requirement,candidate,runtime,plan,directory=inputs
    exact_fetch=None;source=None;source_bytes=None
    if execute_fixture:
        pytest.importorskip('duckdb',reason='Exact SQL execution runs in the existing DuckDB experiment environment')
        # This one explicit positive uses only a new synthetic local source.
        # All other intake tests prohibit SQLite access entirely.
        monkeypatch.setattr(sqlite3,'connect',_SQLITE_CONNECT)
        from core.experiments.exact_fixture import make_exact_fixture_fetcher
        source=directory/'source.sqlite'
        with sqlite3.connect(source) as database:
            database.execute('CREATE TABLE Amounts(Amount integer, Other integer, OrgCode text)')
            database.executemany('INSERT INTO Amounts VALUES(?,?,?)',
                [(value,0,'SYNTHETIC') for value in (-2,0,None,1,3,5)])
        source_bytes=source.read_bytes()
        metadata={'origin':'SYSTEM_TEST_SYNTHETIC','tables':[{'name':'Amounts','columns':[
            {'name':'Amount','type':'integer'},{'name':'Other','type':'integer'},
            {'name':'OrgCode','type':'text'}]}]}
        exact_fetch=make_exact_fixture_fetcher(source,metadata)
        runtime['database']='synthetic'
        runtime['resources']=[{**runtime['resources'][0],'database':'synthetic','columns':[
            {'name':'Amount','type':'int'},{'name':'Other','type':'int'},{'name':'OrgCode','type':'nvarchar'}]}]
        runtime['schema_sha256']=artifact_hash({'resources':runtime['resources']})
        candidate['source_hashes']={'synthetic':hashlib.sha256(source_bytes).hexdigest()}
    requirement['parameters']=[{'name':'org','type':'text'}]
    candidate.update(requirement_sha256=artifact_hash(requirement),parameter_values={'org':'SYNTHETIC'},
                     scope_bindings={'org':'organization'})
    candidate['sha256']=artifact_hash(candidate)
    candidate['field_selection_evidence']=[answer(requirement,candidate,runtime=runtime)];candidate['sha256']=artifact_hash(candidate)
    plan['predicates']=['v.OrgCode=@org']
    root=directory/'runs'/requirement['report_id']/'r1'
    write(directory/'requirement.json',requirement);write(directory/'runtime.json',runtime)
    write(root/'candidate.json',candidate)
    job=dict(requirement='requirement.json',runtime=str(directory/'runtime.json'),confirmation_db='answers.sqlite',output='runs',
        parameters={'org':'SYNTHETIC'},scope_bindings={'org':'organization'},workflow_mode='excel_it',
        presentation={'title':'Synthetic report','columns':[{'name':'amount','label':'Amount'}]})
    write(directory/'job.json',job)
    class FakeConfirmation:
        def __init__(self,*args):pass
        def snapshot(self,*args):
            return {'current_answers':[],'answers':[],'approved_scopes':{'it':[],'finance':[]}}
    monkeypatch.setattr(workflow,'ConfirmationStore',FakeConfirmation)
    monkeypatch.setattr(portal_module,'ConfirmationStore',FakeConfirmation)
    calls=[]
    class FakePlanner:
        def invoke(self,stage,instructions,payload,schema):
            calls.append(payload)
            return SimpleNamespace(data=deepcopy(plan),usage={'input_tokens':0,'output_tokens':0})
    def formal_job(path,*,stage,**options):
        return workflow.run_job(path,stage=stage,client=FakePlanner())
    monkeypatch.setattr(portal_module,'run_job',formal_job)
    monkeypatch.setattr('report_agent.portal.sample_scope.measure_flat_sample_scope',lambda *a,**k:None)
    original_values=[Decimal('-2'),Decimal('0'),None,Decimal('1'),Decimal('3'),Decimal('5')]
    reads=[]
    def fetch(sql,limit):
        assert '10000' in sql and 'Amounts' in sql
        reads.append((sql,limit))
        if exact_fetch is not None:return exact_fetch(sql,limit)
        return [{'amount':value*10000 if value is not None else None} for value in original_values]
    errors=[]
    def sample(*args,**options):
        try:return preview_candidate(*args,**options,fetch=fetch)
        except Exception as error:
            errors.append(repr(error));raise
    monkeypatch.setattr(previews,'preview_with_timeout_recovery',sample)
    task=dict(id='a'*32,report_id=requirement['report_id'],revision=1,
        data={'directory':str(directory),'title':'Synthetic report','synthetic':False})
    portal=Portal.__new__(Portal);portal.config={'workflow_mode':'excel_it'}
    result=portal._run(task,'generate')
    assert result['state']=='html_ready' and result['retrieval_status']=='rows_available', (errors,
        [json.loads(p.read_text(encoding='utf8')) for p in root.glob('planning-*.attempt.json')],
        json.loads((root/'candidate.json').read_text(encoding='utf8')).get('selection_sha256'))
    assert result['row_count']==6 and len(reads)==1 and len(calls)==1
    assert Path(result['html']).is_file()
    current=json.loads((root/'candidate.json').read_text(encoding='utf8'))
    assert current['planning_pending']==[] and not current.get('knowledge_entries')
    assert not FakeConfirmation().snapshot()['approved_scopes']['it']
    assert not any('global' in str(p).lower() or 'KG' in str(p) for p in result.get('pending',[]))
    data=json.loads((Path(result['html']).parent/'data.json').read_text(encoding='utf8'))
    assert len(data['rows'])==6 and data['rows'][2][0] is None
    assert str(data['rows'][0][0])=='-20000' and str(data['rows'][1][0])=='0'
    assert str(data['rows'][-1][0])=='50000'
    if source is not None:assert source.read_bytes()==source_bytes

@pytest.mark.parametrize('notes',[None,'SYSTEM_TEST','Use selected column'])
def test_legacy_workflow_without_directive_needs_no_runtime_and_preserves_bytes(inputs,notes):
    from report_agent.requirements.workflow import _refresh_report_directives
    requirement,candidate,_,_,root=inputs
    if notes is not None:
        candidate['field_selection_evidence']=[answer(requirement,candidate,notes)]
        candidate['sha256']=artifact_hash(candidate)
    write(root/'candidate.json',candidate)
    before=(root/'candidate.json').read_bytes()
    def no_path(key):
        raise AssertionError('Legacy no-directive workflow must not require '+key)
    assert _refresh_report_directives({},no_path,root,requirement,candidate,root/'candidate.json')==candidate
    assert (root/'candidate.json').read_bytes()==before


def legacy_note_task(inputs, *, successor_contract=True):
    from report_agent.requirements.generation import source_identity
    requirement,candidate,runtime,_,base=inputs
    runtime.update(profile_id='synthetic-profile',expected_address='127.0.0.1')
    record=answer(requirement,candidate)
    original=candidate.pop('field_directive_contexts')[record['sha256']]['candidate']
    candidate['field_selection_evidence']=[record]
    if successor_contract:
        identity=source_identity(runtime)
        candidate['query_contract']={'source_id':runtime['source_id'],'database':runtime['database'],
            'resources':deepcopy(runtime['resources'][:1]),'source_identity':identity,
            'source_identity_sha256':artifact_hash(identity)}
    candidate['sha256']=artifact_hash(candidate)
    directory=base/'legacy';run=directory/'runs'/requirement['report_id']/'r1'
    write(directory/'requirement.json',requirement);write(run/'candidate.json',candidate)
    write(run/'candidate-history'/(original['sha256']+'.json'),original)
    # Deliberately global runtime: recovery requires the frozen successor identity.
    write(base/'registered-runtime.json',runtime)
    write(directory/'job.json',{'runtime':str(base/'registered-runtime.json'),
        'confirmation_db':str(directory/'answers.sqlite')})
    task=dict(id='a'*32,report_id=requirement['report_id'],revision=1,data={'directory':str(directory)})
    return task,record,original


@pytest.mark.parametrize('snapshot_answers',[True,False])
def test_portal_recovers_legacy_accepted_note_from_exact_history_for_current_and_next_revision(inputs,snapshot_answers):
    from report_agent.portal.core import Portal
    from report_agent.requirements.generation import compile_query_contract
    from report_agent.requirements.workflow import _refresh_report_directives
    requirement,candidate,runtime,plan,base=inputs
    task,record,original=legacy_note_task(inputs)
    portal=Portal.__new__(Portal);directory,run=portal._paths(task)
    originals={path:path.read_bytes() for path in (directory/'requirement.json',run/'candidate.json',
        run/'candidate-history'/(original['sha256']+'.json'))}
    context=portal._parent_directive_context(task,candidate['sha256'],records=[record])
    assert context['candidate']==candidate
    assert context['field_directive_contexts'][record['sha256']]['original_candidate_sha256']==original['sha256']
    recovery=json.loads((directory/'field-guidance-contexts'/(record['sha256']+'.recovery.json')).read_text())
    assert recovery['origin']=='legacy_recovery' and recovery['captured_at']
    assert recovery['evidence_kind']=='frozen_successor_query_contract'
    job=json.loads((directory/'job.json').read_text())
    bound=_refresh_report_directives(job,lambda key:Path(job[key]),run,requirement,candidate,run/'candidate.json')
    assert compile_query_contract(requirement,bound,runtime,plan)['pending']==[]
    # The original saved files were intact up to explicit workflow application.
    for path,raw in originals.items():
        if path!=run/'candidate.json':assert path.read_bytes()==raw
    snapshot=dict(report_id=requirement['report_id'],revision_id='r1',candidate_sha256=candidate['sha256'],
        automatic_approval=False,candidate_answers=[record] if snapshot_answers else [],warning_answers=[],bundle_sha256=None)
    child=base/'child';write(child/'previous.json',snapshot)
    raw=(child/'previous.json').read_bytes();context['snapshot_sha256']=hashlib.sha256(raw).hexdigest()
    write(child/'context.json',context)
    q2=deepcopy(requirement);q2.update(revision_id='r2',parent_revision_id='r1')
    c2=deepcopy(original);c2.update(revision_id='r2',requirement_sha256=artifact_hash(q2));c2['sha256']=artifact_hash(c2)
    write(child/'runtime.json',runtime)
    job=dict(runtime='runtime.json',previous_feedback_file='previous.json',previous_feedback_sha256=hashlib.sha256(raw).hexdigest(),
        previous_feedback_context_file='context.json',previous_feedback_context_sha256=hashlib.sha256((child/'context.json').read_bytes()).hexdigest())
    next_bound=_refresh_report_directives(job,lambda key:child/job[key],child,q2,c2,child/'candidate.json')
    assert compile_query_contract(q2,next_bound,runtime,plan)['pending']==[]
    assert (child/'previous.json').read_bytes()==raw


def test_portal_legacy_note_without_frozen_source_evidence_is_manager_diagnostic(inputs):
    from report_agent.portal.core import Portal
    task,record,_=legacy_note_task(inputs,successor_contract=False)
    portal=Portal.__new__(Portal);directory,run=portal._paths(task)
    candidate=json.loads((run/'candidate.json').read_text())
    context=portal._parent_directive_context(task,candidate['sha256'],records=[record])
    assert not context.get('field_directive_contexts')
    assert not (directory/'field-guidance-contexts'/(record['sha256']+'.json')).exists()
    receipt=json.loads((run/'field-guidance-recovery.json').read_text())
    assert receipt['unavailable'][0]['answer_sha256']==record['sha256']
    assert receipt['requires_company_answer'] is False

def test_portal_recovers_legacy_note_from_task_local_matching_catalogue_without_contract(inputs):
    from report_agent.portal.core import Portal
    from report_agent.evaluation.catalog_batch import _index
    from report_agent.evidence.schema_scope import model_record_catalog
    requirement,candidate,runtime,_,base=inputs
    index=_index([{'TABLE_SCHEMA':'dbo','TABLE_NAME':'Amounts','TABLE_TYPE':'BASE TABLE'}],
        {'dbo.Amounts':[{'COLUMN_NAME':name,'DATA_TYPE':typ} for name,typ in
            [('Amount','decimal'),('Other','decimal'),('OrgCode','nvarchar')]]})
    candidate.update(index_hash=index.index_hash,source_hashes=dict(index.source_hashes),
        schema_records=model_record_catalog(index,tuple(row.ref_id for row in index.records)))
    candidate['sha256']=artifact_hash(candidate)
    task,record,original=legacy_note_task(inputs,successor_contract=False)
    portal=Portal.__new__(Portal);directory,run=portal._paths(task)
    index.save(directory/'index.json');write(directory/'runtime.json',runtime)
    write(directory/'job.json',{'runtime':str(directory/'runtime.json'),'index':str(directory/'index.json')})
    current=json.loads((run/'candidate.json').read_text())
    context=portal._parent_directive_context(task,current['sha256'],records=[record])
    assert context['field_directive_contexts'][record['sha256']]['original_candidate_sha256']==original['sha256']
    receipt=json.loads((directory/'field-guidance-contexts'/(record['sha256']+'.recovery.json')).read_text())
    assert receipt['evidence_kind']=='task_local_runtime_and_index'
    assert not original.get('query_contract')


@pytest.mark.parametrize('drift',['endpoint','source','resources','index'])
def test_legacy_global_runtime_recovery_rejects_source_or_lineage_drift(inputs,drift):
    from report_agent.portal.core import Portal
    task,record,_=legacy_note_task(inputs)
    requirement,candidate,runtime,_,base=inputs
    portal=Portal.__new__(Portal);directory,run=portal._paths(task)
    if drift=='endpoint':runtime['expected_address']='127.0.0.2'
    elif drift=='source':runtime['source_id']='another-source'
    elif drift=='resources':runtime['resources'][0]['columns']=[]
    else:
        candidate['index_hash']='0'*64;candidate['sha256']=artifact_hash(candidate)
        write(run/'candidate.json',candidate)
    write(base/'registered-runtime.json',runtime)
    context=portal._parent_directive_context(task,candidate['sha256'],records=[record])
    assert not context.get('field_directive_contexts')
    assert not (directory/'field-guidance-contexts'/(record['sha256']+'.json')).exists()


def test_portal_sidecar_loader_compacts_each_original_instead_of_accumulating_trees(inputs):
    from report_agent.requirements.workflow import _answer_directive_contexts
    requirement,candidate,runtime,_,directory=inputs
    records=[];originals={}
    for i in range(30):
        source=deepcopy(candidate)
        row=answer(requirement,source,'Multiply this same selected amount by 10000. Note '+str(i),runtime=runtime)
        context=source['field_directive_contexts'][row['sha256']]
        target=directory/'field-guidance-contexts'/(row['sha256']+'.json')
        write(target,context);originals[target]=target.read_bytes();records.append(row)
    job={'confirmation_db':str(directory/'answers.sqlite')}
    contexts=_answer_directive_contexts(job,lambda key:Path(job[key]),requirement,candidate,records)
    assert len(contexts)==30
    assert all('candidate' not in value and 'original_candidate_sha256' in value for value in contexts.values())
    assert all(path.read_bytes()==raw for path,raw in originals.items())

def test_legacy_recovery_keeps_registered_physical_catalogue_behind_gateway(inputs):
    from report_agent.portal.core import Portal
    requirement,candidate,runtime,_,_=inputs
    runtime['database']='SyntheticGateway'
    task,record,original=legacy_note_task(inputs)
    portal=Portal.__new__(Portal)
    context=portal._parent_directive_context(task,candidate['sha256'],records=[record])
    assert context['field_directive_contexts'][record['sha256']]['original_candidate_sha256']==original['sha256']


def test_legacy_recovery_proof_sha_belongs_to_the_same_frozen_candidate_file(inputs):
    from report_agent.portal.core import Portal
    task,record,_=legacy_note_task(inputs)
    requirement,candidate,_,_,_=inputs
    portal=Portal.__new__(Portal);directory,run=portal._paths(task)
    prior=deepcopy(candidate);write(run/'candidate-history'/(prior['sha256']+'.json'),prior)
    changed=deepcopy(candidate);changed['query_contract']['source_identity_sha256']='0'*64
    changed['sha256']=artifact_hash(changed);write(run/'candidate.json',changed)
    context=portal._parent_directive_context(task,prior['sha256'],records=[record])
    assert context.get('field_directive_contexts')
    receipt=json.loads((directory/'field-guidance-contexts'/(record['sha256']+'.recovery.json')).read_text())
    evidence=receipt['evidence']
    frozen=run/'candidate-history'/(evidence['candidate_sha256']+'.json')
    assert evidence['artifact_sha256']==hashlib.sha256(frozen.read_bytes()).hexdigest()

def test_portal_intake_and_selection_writes_hold_answer_lock_but_release_before_workflow(inputs,monkeypatch):
    from contextlib import contextmanager
    from report_agent.portal.core import Portal
    import report_agent.portal.core as portal_module
    from report_agent.requirements import workflow
    requirement,candidate,runtime,_,directory=inputs
    candidate['field_selection_evidence']=[answer(requirement,candidate)]
    candidate['sha256']=artifact_hash(candidate)
    root=directory/'runs'/requirement['report_id']/'r1'
    write(directory/'requirement.json',requirement);write(root/'candidate.json',candidate)
    write(directory/'discovery'/'runtime.json',runtime)
    job={'runtime':str(directory/'discovery'/'runtime.json'),'relationship_runtime':str(directory/'discovery'/'runtime.json'),
         'discovery_runtime':'registered-config-not-read','output':'runs'}
    write(directory/'job.json',job)
    task=dict(id='a'*32,report_id=requirement['report_id'],revision=1,data={'directory':str(directory),'synthetic':False})
    portal=Portal.__new__(Portal);portal.config={'workflow_mode':'excel_it'}
    active=[];events=[]
    @contextmanager
    def guarded(path):
        assert not active,'Portal must release the intake lock before formal workflow or recursive prepare'
        active.append(path)
        try:yield
        finally:active.pop()
    monkeypatch.setattr(portal_module,'_lock',guarded)
    def confirmation(*args):return {'current_answers':[],'answers':[],'approved_scopes':{'it':[]}}
    monkeypatch.setattr(portal,'_confirmation',confirmation)
    def source(*args,**options):assert active;events.append('source')
    monkeypatch.setattr(portal,'_parent_directive_context',source)
    def refresh(*args,**options):assert active;events.append('refresh');return args[5]
    monkeypatch.setattr(workflow,'_refresh_report_directives',refresh)
    def resolve(*args):assert active;events.append('resolve')
    monkeypatch.setattr('report_agent.portal.resolution.resolve_saved_selection',resolve)
    def formal(*args,**options):assert not active;events.append('formal');return {'state':'synthetic_done'}
    monkeypatch.setattr(portal_module,'run_job',formal)
    assert portal._run(task,'prepare')['state']=='synthetic_done'
    assert events==['source','refresh','refresh','resolve','formal']

def test_nonblocking_portal_intake_rejects_concurrent_answer_before_it_can_be_saved(inputs,monkeypatch):
    from report_agent.portal.core import Portal
    import report_agent.portal.core as portal_module
    requirement,candidate,runtime,_,directory=inputs
    candidate['field_selection_evidence']=[answer(requirement,candidate)];candidate['sha256']=artifact_hash(candidate)
    root=directory/'runs'/requirement['report_id']/'r1'
    write(directory/'requirement.json',requirement);write(root/'candidate.json',candidate)
    write(directory/'runtime.json',runtime);write(directory/'job.json',{'runtime':str(directory/'runtime.json'),'output':'runs'})
    task=dict(id='a'*32,report_id=requirement['report_id'],revision=1,data={'directory':str(directory),'synthetic':False})
    portal=Portal.__new__(Portal);portal.config={'workflow_mode':'excel_it'};portal.store=_MemoryTasks({task['id']:task})
    attempted=[];saved=[]
    class FakeAnswers:
        def __init__(self,*args):pass
        def append_answer(self,*args,**options):saved.append(args);raise AssertionError('Concurrent answer reached append')
    monkeypatch.setattr(portal_module,'ConfirmationStore',FakeAnswers)
    def confirmation(*args):
        if not attempted:
            attempted.append(True)
            with pytest.raises(OSError):
                portal.answer(task['id'],dict(candidate_sha256=candidate['sha256'],field_id='amount',
                    ref_id=candidate['selected_fields']['amount'],decision='accepted',notes='New explicit times 100.',
                    idempotency_key='concurrent'),{'role':'it','reviewer':'PRIVATE PERSON'})
        return {'current_answers':[],'answers':[],'approved_scopes':{'it':[]}}
    monkeypatch.setattr(portal,'_confirmation',confirmation)
    monkeypatch.setattr(portal_module,'run_job',lambda *a,**k:{'state':'synthetic_done'})
    assert portal._run(task,'prepare')['state']=='synthetic_done'
    assert attempted and saved==[]


def test_preview_never_attaches_old_snapshot_to_a_changed_candidate(inputs,monkeypatch):
    import report_agent.requirements.preview as previews
    original=previews.preview_candidate
    def changed(candidate,requirement,runtime,parameters,root,**options):
        result=original(candidate,requirement,runtime,parameters,root,**options)
        newer=deepcopy(candidate);newer['synthetic_concurrent_change']=True;newer['sha256']=artifact_hash(newer)
        write(Path(root)/'candidate.json',newer)
        return result
    monkeypatch.setattr(previews,'preview_candidate',changed)
    with pytest.raises(ValueError,match='Candidate changed during read-only preview'):
        test_portal_directive_can_deliver_six_real_fixture_rows_without_final_business_approval(inputs,monkeypatch,False)
    assert json.loads(next(inputs[4].glob('runs/*/r1/candidate.json')).read_text(encoding='utf8'))['synthetic_concurrent_change'] is True
