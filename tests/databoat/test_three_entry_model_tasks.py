"""Preparation and local driver checks; never invoke a paid model."""
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest


@pytest.fixture
def prepared(tmp_path):
    from core.experiments.model_tasks import prepare_three_entry_model_experiment
    workspace=tmp_path/'workspace'; workspace.mkdir()
    auth=tmp_path/'auth'; auth.mkdir(); (auth/'sentinel').write_text('untouched')
    result=prepare_three_entry_model_experiment(tmp_path/'experiment', model='SYSTEM_TEST_MODEL',
        codex_home=auth, workspace=workspace)
    return result


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def test_prepared_tasks_share_one_approved_synthetic_knowledge_version(prepared):
    from report_agent.migration.generation_job import generate_report
    from core.semantics import SemanticRepository
    from core.execution import digest

    platform=read(prepared['platform'])
    database=Path(prepared['root'])/platform['knowledge_db']
    expected=prepared['shared_entry']
    context=prepared['knowledge_context']
    assert [{k:row[k] for k in ('entry_id','version','sha256')}
        for row in SemanticRepository(database).retrieve(context, record_use=False)['entries']] == [expected]
    for entry in prepared['applications'].values():
        for task_path in entry['tasks']:
            assert read(task_path)['knowledge_context'] == context
    migration=read(prepared['applications']['report_migration']['jobs'][0])
    assert hashlib.sha256(Path(migration['source_cpt']).read_bytes()).hexdigest() == migration['source_sha256']
    assert read(migration['semantic_knowledge_file'])['database'] == str(database)
    result=generate_report(prepared['applications']['report_migration']['jobs'][0])
    assert result['state']=='preflight' and result['semantic_knowledge']['entry_count']==1
    assert result['codex_invoked'] is False and result['database_accessed'] is False
    runtime=read(prepared['runtime'])
    assert runtime['schema_sha256']==digest({'resources':runtime['resources']})
    assert runtime['qa_scope']['company_scope']=='DEMO'
    assert prepared['paid_model_called'] is False and prepared['business_approved'] is False


def test_source_bindings_and_workspace_do_not_expose_fixture_rows(prepared):
    root=Path(prepared['root'])
    for relative,fingerprint in prepared['input_files'].items():
        assert hashlib.sha256((root/relative).read_bytes()).hexdigest()==fingerprint
    for relative,fingerprint in prepared['implementation'].items():
        source=Path(__file__).resolve().parents[2]/relative
        assert hashlib.sha256(source.read_bytes()).hexdigest()==fingerprint
    assert list(Path(prepared['workspace']).iterdir()) == []
    assert (Path(prepared['codex_home'])/'sentinel').read_text() == 'untouched'
    for app in prepared['applications'].values():
        for path in app['jobs']+app['tasks']:
            text=Path(path).read_text(encoding='utf8')
            assert 'evaluator_only' not in text and 'evaluatorOnly' not in text
            assert 'DEMO-001' not in text and '10000.00' not in text
    qa=[read(path) for path in prepared['applications']['data_qa']['jobs']]
    assert len(qa)==2 and qa[0]['request_id']!=qa[1]['request_id']
    assert qa[0]['session_id']==qa[1]['session_id']
    assert qa[0]['output']==qa[1]['output']
    assert qa[0]['query_contract']==qa[1]['query_contract']
    assert not Path(qa[0]['query_contract']).exists(), 'QA must use the actual subsequent HTML plan'


def test_existing_output_and_nonempty_model_workspace_are_refused(tmp_path):
    from core.experiments.model_tasks import prepare_three_entry_model_experiment
    workspace=tmp_path/'workspace'; workspace.mkdir(); (workspace/'private.txt').write_text('keep')
    with pytest.raises(ValueError, match='empty'):
        prepare_three_entry_model_experiment(tmp_path/'new', model='MODEL',codex_home=tmp_path/'auth',workspace=workspace)
    assert not (tmp_path/'new').exists()
    (workspace/'private.txt').unlink(); output=tmp_path/'existing'; output.mkdir()
    with pytest.raises(FileExistsError):
        prepare_three_entry_model_experiment(output,model='MODEL',codex_home=tmp_path/'auth',workspace=workspace)


def test_fixture_fetcher_executes_only_registered_readonly_local_queries(prepared):
    from core.experiments.model_tasks import make_fixture_fetcher
    fetch=make_fixture_fetcher(prepared['manifest'])
    source=Path(prepared['source_database']); before=source.read_bytes()
    rows=fetch("SELECT TOP 10 Code AS order_number, Amount AS amount FROM dbo.Orders WHERE Org = 'DEMO'",10)
    assert rows==[{'order_number':'DEMO-001','amount':'10000.00'},
                  {'order_number':'DEMO-002','amount':'2500.50'}]
    for sql in ('DELETE FROM dbo.Orders','SELECT TOP 2 Password FROM dbo.Orders',
                'SELECT TOP 2 Code FROM dbo.Unknown'):
        with pytest.raises(ValueError): fetch(sql,10)
    assert source.read_bytes()==before
    assert fetch.receipts and all(row['database_modified'] is False for row in fetch.receipts)


def test_fixture_source_change_is_rejected_before_execution(prepared):
    from core.experiments.model_tasks import make_fixture_fetcher
    fetch=make_fixture_fetcher(prepared['manifest'])
    with sqlite3.connect(prepared['source_database']) as db:
        db.execute("INSERT INTO Orders VALUES('new','DEMO','1.00')")
    with pytest.raises(ValueError, match='fingerprint'):
        fetch('SELECT TOP 2 Code FROM dbo.Orders',2)


def test_dry_run_does_not_start_models_or_create_execution_state(prepared):
    from core.experiments.model_tasks import run_three_entry_model_experiment
    result=run_three_entry_model_experiment(prepared['manifest'])
    assert result['state']=='prepared' and result['paid_model_called'] is False
    assert not (Path(prepared['root'])/'execution-state.json').exists()
    assert not (Path(prepared['root'])/'report_migration/runs').exists()


def test_nonmodel_inspection_can_read_metadata_after_workspace_cache_exists(prepared):
    from core.experiments.model_tasks import run_three_entry_model_experiment
    (Path(prepared['workspace'])/'codex-cache').write_text('non-evaluator cache')
    assert run_three_entry_model_experiment(prepared['manifest'])['state']=='prepared'


@pytest.mark.parametrize('relative', ['core/execution/queries.py','core/semantics/store.py',
    'report_agent/migration/generation_job.py','report_agent/prompts/benchmark_migration.txt','apps/data_qa/service.py'])
def test_changed_formal_source_refuses_prepared_experiment(prepared,monkeypatch,relative):
    from core.experiments.model_tasks import run_three_entry_model_experiment
    target=Path(__file__).resolve().parents[2]/relative
    original=Path.read_bytes
    def altered(path):
        data=original(path)
        return data+b'\n# isolated source-change simulation\n' if path.resolve()==target else data
    monkeypatch.setattr(Path,'read_bytes',altered)
    with pytest.raises(ValueError,match='implementation fingerprint'):
        run_three_entry_model_experiment(prepared['manifest'])


def test_prepare_cli_emits_real_model_entry_manifest_without_running_it(tmp_path):
    workspace=tmp_path/'workspace'; workspace.mkdir()
    script=Path(__file__).resolve().parents[2]/'scripts/prepare_three_entry_model_experiment.py'
    run=subprocess.run([sys.executable,str(script),'--output',str(tmp_path/'new'),'--model','SYSTEM_TEST_MODEL',
        '--codex-home',str(tmp_path/'auth'),'--workspace',str(workspace)],capture_output=True,text=True)
    assert run.returncode==0, run.stderr
    manifest=read(json.loads(run.stdout)['manifest'])
    assert manifest['execution_adapter']=='registered_readonly_local_sqlite_callback'
    assert manifest['default_model_factory'] is True
    assert manifest['paid_model_called'] is False
    assert any('run_three_entry_model_experiment.py' in str(command) for command in manifest['commands'])


def test_model_audit_counts_failed_calls_and_keeps_unknown_usage_unknown(tmp_path):
    from core.experiments.model_tasks import _audits
    folder=tmp_path/'model-audit/invocations'; folder.mkdir(parents=True)
    for name,row in [('success',dict(version=1,status='succeeded',stage='qa_sql',prompt_sha256='a'*64,
                                usage=dict(input_tokens=10,output_tokens=2))),
                     ('failure',dict(version=1,status='failed',stage='qa_sql',prompt_sha256='b'*64,usage=None)),
                     ('invalid',{})]:
        (folder/(name+'.json')).write_text(json.dumps(row),encoding='utf8')
    result=_audits(tmp_path)
    assert result['recorded_model_invocations']==2 and result['failed']==1
    assert result['known_input_tokens']==10 and result['known_output_tokens']==2
    assert result['usage_complete'] is False and len(result['invalid_receipts'])==1


def test_stage_failures_are_retained_and_uncertain_stages_are_not_replayed(tmp_path):
    from core.experiments.model_tasks import _stage
    state={'stages':{}}; calls=[]
    def failing_call():
        calls.append('attempted'); raise RuntimeError('synthetic failure')
    first=_stage(tmp_path,state,'model',failing_call)
    assert first['state']=='framework_exception'
    assert _stage(tmp_path,state,'model',failing_call)==first and len(calls)==1
    state['stages']['uncertain']={'state':'started'}
    with pytest.raises(ValueError,match='will not be replayed'):
        _stage(tmp_path,state,'uncertain',failing_call)
    assert len(calls)==1


def test_failed_idempotency_observation_cannot_turn_into_success_on_resume(tmp_path):
    from core.experiments.model_tasks import _check_qa_idempotency, _stage
    state={'stages':{}}; expected={'state':'answered'}
    def unexpected_new_call():
        folder=tmp_path/'audit/invocations'; folder.mkdir(parents=True)
        (folder/'new.json').write_text(json.dumps(dict(version=1,status='succeeded',stage='qa_sql',
            prompt_sha256='a'*64,usage=dict(input_tokens=1,output_tokens=1))),encoding='utf8')
        return expected
    first=_stage(tmp_path,state,'idempotency',lambda:_check_qa_idempotency(tmp_path,unexpected_new_call,expected))
    assert first['same_result'] is True and first['zero_new_model_invocations'] is False
    repeated=_stage(tmp_path,state,'idempotency',lambda:pytest.fail('Do not repeat an observation'))
    assert repeated==first and repeated['zero_new_model_invocations'] is False


def test_unavailable_html_plan_leaves_two_explicit_unexecuted_qa_records(prepared,monkeypatch):
    from core.experiments import model_tasks
    calls=[]
    class UnavailableFramework:
        def __init__(self,config):pass
        def run(self,task,**options):
            calls.append(task)
            return {'state':'synthetic_unavailable'}
    monkeypatch.setattr(model_tasks,'Framework',UnavailableFramework)
    result=model_tasks.run_three_entry_model_experiment(prepared['manifest'],live=True)
    assert result['state']=='finished_with_pending' and len(calls)==2
    for row in result['applications']['data_qa'].values():
        assert row.get('state')=='dependency_unavailable'
        assert row['model_invoked'] is False and row['query_executed'] is False and row['pending']
    assert result['applications']['data_qa']['first']['request_id'] != result['applications']['data_qa']['second']['request_id']


@pytest.mark.parametrize('tamper',['none','candidate','html_css','html_snapshot','qa_contract','audit_added','audit_changed','artifact_removed'])
def test_formal_html_qa_plumbing_with_test_responses_does_not_claim_real_model_success(prepared,monkeypatch,tamper):
    """Injected test responses verify plumbing only; missing real audits must fail E3."""
    from types import SimpleNamespace
    import core.framework as framework
    from core.experiments.model_tasks import run_three_entry_model_experiment
    from report_agent.agents.codex_exec import CodexExecClient
    from report_agent.domain.artifacts import ModelUsage

    calls=[]
    def synthetic_invoke(self,stage,instructions,payload,schema):
        calls.append(stage)
        audit=self.config.audit_directory/'invocations';audit.mkdir(parents=True,exist_ok=True)
        (audit/(stage+'-test-only.json')).write_text(json.dumps({'version':0,'stage':stage,'synthetic_response_only':True}),encoding='utf8')
        assert 'evaluator_only' not in json.dumps(payload) and 'DEMO-001' not in json.dumps(payload)
        if stage=='requirements_plan':
            data=dict(projections=[dict(field_id='order_number',expression='o.Code',type='text'),
                dict(field_id='amount',expression='o.Amount',type='decimal')],source=dict(table='dbo.Orders',alias='o'),
                joins=[],predicates=['o.Org = @org'],group_by=[],order_by=[],distinct=False,business_top=None,pending=[])
        else:
            data=dict(sql='SELECT o.Code AS order_number, o.Amount AS amount FROM dbo.Orders AS o WHERE o.Org = @org',pending=[])
            if stage=='requirements_sql':data['implemented_field_ids']=['order_number','amount']
        return SimpleNamespace(data=data,usage=ModelUsage(stage,0,0,'SYSTEM_TEST_RESPONSE_ONLY'))
    monkeypatch.setattr(CodexExecClient,'invoke',synthetic_invoke)
    def synthetic_migration(*args,**options):
        target=Path(prepared['root'])/'report_migration/runs/candidate.cpt';target.parent.mkdir(parents=True)
        target.write_bytes(b'<SYSTEM_TEST_SYNTHETIC_TEST_ARTIFACT/>')
        return dict(state='generation_blocked',candidate_generated=False,candidate_file=str(target))
    monkeypatch.setattr(framework,'run_migration',synthetic_migration)
    result=run_three_entry_model_experiment(prepared['manifest'],live=True)
    assert result['state']=='finished_with_pending' and result['paid_model_called'] is False
    observed=read(result['applications']['html_reports']['candidate'])
    assert result['applications']['html_reports']['state']=='html_ready', {'calls':calls,
        'missing':observed.get('missing'),'pending':observed.get('planning_pending'),'has_contract':bool(observed.get('query_contract'))}
    assert result['applications']['html_reports']['delivery_scope']=='full'
    assert result['applications']['data_qa']['first']['state']=='answered'
    assert result['applications']['data_qa']['second']['state']=='answered'
    assert result['strict_success']['idempotency'] is True
    assert result['strict_success']['source_unchanged'] is True
    assert result['strict_success']['shared_knowledge'] is False, 'Missing migration receipt cannot pass shared knowledge'
    assert calls==['requirements_plan','requirements_sql','qa_sql','qa_sql']
    before=list(calls)
    (Path(prepared['workspace'])/'codex-cache').write_text('non-evaluator cache')
    if tamper!='none':
        candidate=Path(result['applications']['report_migration']['candidate_file'])
        bundle=Path(result['applications']['html_reports']['html']).parent
        if tamper=='artifact_removed':candidate.unlink()
        else:
            if tamper=='candidate':target=candidate
            elif tamper=='html_css':target=next(bundle.rglob('*.css'))
            elif tamper=='html_snapshot':target=bundle/'data.json'
            elif tamper=='qa_contract':target=Path(prepared['root'])/'data_qa/html-contract.json'
            elif tamper=='audit_changed':target=next(Path(prepared['root']).glob('**/invocations/*.json'))
            else:
                target=Path(prepared['root'])/'extra/invocations/added.json';target.parent.mkdir(parents=True)
            target.write_text('{}',encoding='utf8')
        with pytest.raises(ValueError,match='artifact|bundle|audit'):
            run_three_entry_model_experiment(prepared['manifest'],live=True)
        assert calls==before
        return
    assert run_three_entry_model_experiment(prepared['manifest'],live=True)==result
    assert calls==before
