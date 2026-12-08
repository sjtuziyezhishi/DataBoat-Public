import json
from pathlib import Path
import pytest

def write(path, value):
    path.write_text(json.dumps(value), encoding='utf-8')
    return path

def setup(tmp_path, app):
    from core.semantics import KnowledgeStore
    KnowledgeStore(tmp_path/'knowledge.sqlite')
    write(tmp_path/'config.json', {'schema_version':1,'knowledge_db':'knowledge.sqlite','output':'platform-runs'})
    context={'terms':['order code'],'source_id':'demo','organization':'DEMO','schema_sha256':'a'*64,'on_date':'2026-11-24','scope':['field:order_number']}
    write(tmp_path/'runtime.json', {'source_id':'demo','schema_sha256':'a'*64,'resources':[]})
    write(tmp_path/'requirement.json', {'scope':{'organization':{'state':'confirmed','value':'DEMO'}},'fields':[{'id':'order_number'}]})
    job={'output':'result','runtime':'runtime.json','requirement':'requirement.json'} if app=='html_reports' else {'output':'result','source_cpt':'source.cpt'} if app=='report_migration' else {'output':'result','runtime':'runtime.json','query_contract':'contract.json'}
    write(tmp_path/'job.json',job)
    write(tmp_path/'task.json', {'application':app,'job':'job.json','knowledge_context':context})
    return tmp_path/'config.json',tmp_path/'task.json'

@pytest.mark.parametrize('app,method,key',[('html_reports','run_html','knowledge_db'),('report_migration','run_migration','semantic_knowledge_file'),('data_qa','run_qa','knowledge_request')])
def test_dispatch_binds_one_knowledge_database_without_mutating_job(tmp_path, monkeypatch,app,method,key):
    import core.framework as framework
    config,task=setup(tmp_path,app); original=(tmp_path/'job.json').read_bytes(); seen=[]
    def engine(path,**kwargs):
        job=json.loads(Path(path).read_text()); seen.append((job,kwargs))
        if key=='knowledge_db': assert job[key]==str((tmp_path/'knowledge.sqlite').resolve())
        else: assert json.loads(Path(job[key]).read_text())['database']==str((tmp_path/'knowledge.sqlite').resolve())
        assert Path(job['output']).is_absolute()
        return {'state':'test_only'}
    monkeypatch.setattr(framework,method,engine)
    assert framework.Framework(config).run(task)['state']=='test_only'
    assert len(seen)==1 and (tmp_path/'job.json').read_bytes()==original
    assert list((tmp_path/'platform-runs').rglob('framework-binding.json'))

def test_foreign_knowledge_database_is_not_silently_replaced(tmp_path,monkeypatch):
    from core.framework import Framework
    config,task=setup(tmp_path,'html_reports');job=json.loads((tmp_path/'job.json').read_text());job['knowledge_db']='other.sqlite';write(tmp_path/'job.json',job)
    with pytest.raises(ValueError,match='knowledge'):Framework(config).run(task)

def test_html_context_organization_mismatch_is_rejected(tmp_path):
    from core.framework import Framework
    config,task=setup(tmp_path,'html_reports');value=json.loads(task.read_text());value['knowledge_context']['organization']='OTHER';write(task,value)
    with pytest.raises(ValueError,match='organization'):Framework(config).run(task)


def test_portal_global_database_binding_is_shared_and_nonmutating(tmp_path):
    from core.framework import portal_config
    from core.semantics import KnowledgeStore
    db=tmp_path/'knowledge.sqlite';KnowledgeStore(db)
    config={'knowledge_db':str(db),'profiles':{'demo':{'label':'Demo','organization':'DEMO'}}}
    result=portal_config(config)
    assert result['profiles']['demo']['knowledge_db']==str(db)
    assert 'knowledge_db' not in config['profiles']['demo']
    config['profiles']['demo']['knowledge_db']=str(tmp_path/'other.sqlite')
    with pytest.raises(ValueError,match='knowledge'):portal_config(config)


def test_html_knowledge_cannot_broaden_explicit_framework_terms(tmp_path):
    from tests.report_agent.test_html_semantic_repository import inputs
    from report_agent.knowledge.integration import attach_confirmed_knowledge
    req,candidate,runtime,store,row=inputs(tmp_path);store.put(row)
    context={'terms':['different-term'],'source_id':runtime['source_id'],'organization':'org','schema_sha256':'a'*64,'on_date':'2026-11-24','scope':['field:amount']}
    got=attach_confirmed_knowledge(candidate,req,runtime,store,'2026-11-24',retrieval_context=context)
    assert got['knowledge_entries']==[]
    assert got['knowledge_retrieval_context']==context


def test_migration_feedback_transport_config_keeps_original_relative_base(tmp_path,monkeypatch):
    import core.framework as framework
    config,task=setup(tmp_path,'report_migration')
    job=json.loads((tmp_path/'job.json').read_text())
    job['evidence_feedback']={'enabled':True,'inventory_file':'inventory.json','transport_config':'transport.json'}
    write(tmp_path/'job.json',job)
    def engine(path,**options):
        saved=json.loads(Path(path).read_text())
        assert saved['evidence_feedback']['transport_config']==str(tmp_path/'transport.json')
        return {'state':'test_only'}
    monkeypatch.setattr(framework,'run_migration',engine)
    framework.Framework(config).run(task)


@pytest.mark.parametrize('absolute', [False, True])
def test_migration_scope_and_module_paths_keep_original_job_base_without_rewriting_inputs(tmp_path, monkeypatch, absolute):
    import core.framework as framework
    config, task = setup(tmp_path, 'report_migration')
    scope = write(tmp_path/'scope.json', {'private':'synthetic scope input'})
    manifest = write(tmp_path/'modules.json', {'private':'synthetic module input'})
    original = json.loads((tmp_path/'job.json').read_text())
    original['source_view_scope'] = {'file':str(scope) if absolute else 'scope.json', 'sha256':'a'*64}
    original['static_module_evidence'] = {'manifest_file':str(manifest) if absolute else 'modules.json',
        'manifest_sha256':'b'*64, 'target_identity':{'database':'synthetic', 'endpoint':'synthetic-endpoint'}}
    write(tmp_path/'job.json', original)
    before = {path:path.read_bytes() for path in [tmp_path/'job.json', scope, manifest]}
    def engine(path, **options):
        job = json.loads(Path(path).read_text())
        assert job['source_view_scope'] == {**original['source_view_scope'], 'file':str(scope.resolve())}
        assert job['static_module_evidence'] == {**original['static_module_evidence'], 'manifest_file':str(manifest.resolve())}
        return {'state':'preflight-only-no-model'}
    monkeypatch.setattr(framework, 'run_migration', engine)
    assert framework.Framework(config).run(task)['state'] == 'preflight-only-no-model'
    assert before == {path:path.read_bytes() for path in before}


def test_duplicate_dispatch_is_reported_running_without_rewriting_or_replay(tmp_path,monkeypatch):
    import threading
    import core.framework as framework
    config,task=setup(tmp_path,'report_migration')
    entered=threading.Event();release=threading.Event();calls=[];results=[]
    def engine(path,**options):
        calls.append(path);entered.set();assert release.wait(10)
        return {'state':'test_only'}
    monkeypatch.setattr(framework,'run_migration',engine)
    def first():results.append(framework.Framework(config).run(task))
    thread=threading.Thread(target=first);thread.start()
    try:
        assert entered.wait(10)
        result=framework.Framework(config).run(task)
        assert result['state']=='task_in_progress'
        assert len(calls)==1
    finally:release.set();thread.join(10)
    assert results==[{'state':'test_only'}]
