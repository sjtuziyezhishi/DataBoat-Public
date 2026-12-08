"""Synthetic module facts at the real role/job boundaries; zero external calls."""
from copy import deepcopy
import hashlib,json
from types import SimpleNamespace

import pytest

from report_agent.evidence.models import CandidateEvidenceSet, EvidencePack, EvidenceSelection
from report_agent.orchestration.codex_factory import CodexAgentContext
from tests.report_agent.test_static_module_evidence import catalog,fixture,prepare


def context(tmp_path,*,private=False,selected=False):
    path,_,_=fixture(tmp_path);bundle=prepare(path);records,refs,source=catalog()
    candidates=CandidateEvidenceSet('synthetic-report',source,source,refs,(),(),(),40)
    pack=EvidencePack.for_planner_direct(candidates)
    if selected:
        chosen=tuple(ref for ref in refs if ref.startswith(('schema:u9:table:dbo.A', 'schema:u9:column:dbo.A.'))
                     and not ref.startswith(('schema:u9:table:dbo.AB','schema:u9:column:dbo.AB.')))
        pack=EvidencePack.from_expert(candidates,selected_schema_refs=chosen,selected_mapping_refs=(),
            selected_skill_refs=(),unresolved_questions=(),evidence_refs=chosen)
    evidence={'record_catalog':records,'static_module_evidence':bundle}
    return CodexAgentContext('synthetic-report','migration','U9',evidence=evidence,evidence_pack=pack,
        private_source={'static_module_evidence':bundle} if private else None),bundle


@pytest.mark.parametrize('role',['requirement','supervisor','reviewer'])
@pytest.mark.parametrize('private',[False,True])
def test_module_context_is_explicitly_removed_from_forbidden_roles(tmp_path,role,private):
    ctx,_=context(tmp_path,private=private)
    assert 'static_module_evidence' not in ctx.to_dict(role)['evidence']


def test_generation_role_receives_literal_free_facts_bound_to_selected_schema(tmp_path):
    ctx,bundle=context(tmp_path)
    wire=ctx.to_dict('monolithic')
    assert wire['evidence']['static_module_evidence']==bundle
    encoded=json.dumps(wire)
    assert all(value not in encoded for value in ('PRIVATE_LITERAL','927315','CREATE VIEW','synthetic-endpoint'))
    assert bundle['business_verified'] is False


def test_expert_selection_cannot_reintroduce_unselected_columns_via_module_facts(tmp_path):
    ctx,original=context(tmp_path,selected=True);before=deepcopy(original)
    result=ctx.to_dict('monolithic')['evidence']
    refs={row['ref_id'] for row in result['schema_records']}
    assert all(set(fact['schema_refs'])<=refs for fact in result['static_module_evidence']['facts'])
    assert result['static_module_evidence']['state']=='partial'
    assert original==before


def test_rehashed_raw_text_injected_into_module_bundle_is_rejected_at_role_boundary(tmp_path):
    ctx,bundle=context(tmp_path)
    bundle['definition']='SELECT SECRET_LITERAL'
    canonical={k:v for k,v in bundle.items() if k!='bundle_sha256'}
    bundle['bundle_sha256']=hashlib.sha256(json.dumps(canonical,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    with pytest.raises(ValueError):ctx.to_dict('monolithic')


def test_data_expert_uses_the_same_closed_module_projection(tmp_path):
    from report_agent.evidence.preparation import build_codex_data_expert
    path,_,_=fixture(tmp_path);bundle=prepare(path);records,refs,source=catalog()
    expert=build_codex_data_expert(SimpleNamespace(),'synthetic-report',record_catalog=records,static_module_evidence=bundle)
    assert expert.agent.context['static_module_evidence']==bundle
    assert 'PRIVATE_LITERAL' not in json.dumps(expert.agent.context)


@pytest.mark.parametrize('role',['requirement','supervisor','reviewer'])
def test_direct_stage_also_strips_reserved_module_context(tmp_path,role):
    from report_agent.agents.codex_stage import CodexStageAgent
    path,_,_=fixture(tmp_path);bundle=prepare(path)
    stage=CodexStageAgent(role,'synthetic',SimpleNamespace(schema={}),SimpleNamespace(),
        context={'static_module_evidence':bundle,'evidence':{'static_module_evidence':bundle}})
    assert 'static_module_evidence' not in stage.context
    assert 'static_module_evidence' not in stage.context['evidence']


def test_direct_generation_stage_rejects_unbound_module_context(tmp_path):
    from report_agent.agents.codex_stage import CodexStageAgent
    path,_,_=fixture(tmp_path);bundle=prepare(path)
    with pytest.raises(ValueError):
        CodexStageAgent('monolithic','synthetic',SimpleNamespace(schema={}),SimpleNamespace(),
            context={'static_module_evidence':bundle})


@pytest.fixture
def migration(tmp_path,monkeypatch):
    from tests.report_agent.test_report_generation_job import GenerationJobTests,Bundle,Candidate,Review
    from report_agent.evidence.index import EvidenceRecord,NormalizedEvidenceIndex
    import report_agent.migration.generation_job as engine
    case=GenerationJobTests();case.setUp();root=case.root
    records,refs,source=catalog();fields=('ref_id','source','name','display_name','parent_ref','terms','relation_refs','source_hash')
    index=NormalizedEvidenceIndex(1,tuple(EvidenceRecord(**{key:row[key] for key in fields}) for row in records.values()),
        {'u9':source},{'origin':'live-u9-catalog','live_schema_hash':source})
    index.save(root/'index.json')
    raw=(root/'source.cpt').read_bytes().replace(b'SELECT TOP 10 code AS code FROM dbo.old_items',b'SELECT TOP 10 ID AS ID FROM dbo.old_A')
    (root/'source.cpt').write_bytes(raw);case.job['source_sha256']=hashlib.sha256(raw).hexdigest()
    path,manifest,_=fixture(root)
    case.job['static_module_evidence']={'manifest_file':path.name,'manifest_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
        'target_identity':manifest['target_identity']};case.job['retrieval_budget']=40;case.write()
    contexts=[];runtimes=[]
    class Client:
        def __init__(self,config):self.config=config;runtimes.append(config)
    class Factory:
        def __init__(self,client,ctx):self.ctx=ctx
        def build(self,architecture):return self
        def run(self,ctx):
            contexts.append(self.ctx)
            return SimpleNamespace(bundle=Bundle(Candidate('SELECT TOP 10 a.ID AS ID FROM dbo.A AS a'),Review('needs_human')),
                total_tokens=0,usage_complete=True,usages=(),retries=0)
    monkeypatch.setattr(engine,'CodexExecClient',Client);monkeypatch.setattr(engine,'CodexVariantFactory',Factory)
    try:yield SimpleNamespace(case=case,root=root,job=root/'job.json',contexts=contexts,runtimes=runtimes)
    finally:case.tearDown()


def test_nonlive_job_validates_and_fingerprints_module_input_without_runtime(migration):
    from report_agent.migration.generation_job import generate_report
    result=generate_report(migration.job)
    assert result['static_module_evidence']['configured'] is True
    assert result['static_module_evidence']['datasets']
    assert all(item['fact_count']>0 for item in result['static_module_evidence']['datasets'].values())
    assert migration.runtimes==[] and not (migration.root/'run').exists()


def test_live_job_delivers_closed_module_facts_without_new_calls_on_resume(migration):
    from report_agent.migration.generation_job import generate_report
    result=generate_report(migration.job,live=True)
    assert result['report_delivered'] and len(migration.contexts)==1
    payload=migration.contexts[0].to_dict('monolithic')
    assert payload['evidence']['static_module_evidence']['facts']
    assert 'PRIVATE_LITERAL' not in json.dumps(payload)
    repeated=generate_report(migration.job,live=True,resume=True)
    assert repeated['input_hash']==result['input_hash'] and len(migration.contexts)==1


def test_unavailable_optional_module_context_records_manager_task_and_keeps_cpt(migration):
    from report_agent.migration.generation_job import generate_report
    capture=migration.root/'capture.json';capture.write_bytes(capture.read_bytes()+b' ')
    result=generate_report(migration.job,live=True)
    assert result['report_delivered']
    tasks=[r for r in result['technical_tasks'] if r['kind']=='static_module_evidence_unavailable']
    assert tasks and all(r['owner']=='framework_manager' and r['requires_company_answer'] is False for r in tasks)
    assert all('static_module_evidence' not in ctx.to_dict('monolithic')['evidence'] for ctx in migration.contexts)


def test_completed_resume_rejects_changed_static_module_input_before_runtime(migration):
    from report_agent.migration.generation_job import generate_report
    first=generate_report(migration.job,live=True);count=len(migration.runtimes)
    capture=migration.root/'capture.json';capture.write_bytes(capture.read_bytes()+b' ')
    with pytest.raises(ValueError,match='input|mismatch|frozen'):generate_report(migration.job,live=True,resume=True)
    assert len(migration.runtimes)==count and first['report_delivered']


def test_module_context_obeys_existing_final_prompt_budget(tmp_path):
    from report_agent.agents.codex_exec import CodexExecClient
    from report_agent.agents.base import DeterministicHardFailure
    ctx,_=context(tmp_path)
    payload=ctx.to_dict('monolithic')
    payload['notes']='字'*360000
    with pytest.raises(DeterministicHardFailure,match='byte limit'):
        CodexExecClient._build_prompt('source structural facts',payload)


def test_damaged_manifest_keeps_delivery_and_is_frozen_for_resume(migration):
    from report_agent.migration.generation_job import generate_report
    path=migration.root/'manifest.json';path.write_text('invalid metadata',encoding='utf8')
    first=generate_report(migration.job,live=True)
    assert first['report_delivered']
    assert any(t['kind']=='static_module_evidence_unavailable' for t in first['technical_tasks'])
    count=len(migration.runtimes)
    assert generate_report(migration.job,live=True,resume=True)['input_hash']==first['input_hash']
    assert len(migration.runtimes)==count
    path.write_text('changed invalid metadata',encoding='utf8')
    with pytest.raises(ValueError,match='input|mismatch|frozen'):
        generate_report(migration.job,live=True,resume=True)
    assert len(migration.runtimes)==count


def test_private_source_alone_cannot_inject_reserved_module_channel(tmp_path):
    ctx,_=context(tmp_path,private=True)
    ctx.evidence.pop('static_module_evidence')
    assert 'static_module_evidence' not in ctx.to_dict('monolithic')['evidence']


def test_static_facts_are_typed_supporting_citations_without_identifier_authority(tmp_path):
    from report_agent.agents.codex_stage import CodexStageAgent
    from report_agent.orchestration.codex_factory import CodexVariantFactory
    from report_agent.domain.artifacts import IdentifierHypothesis,QueryPlan
    ctx,bundle=context(tmp_path);physical='schema:u9:column:dbo.A.ID'
    fact=next(row['fact_id'] for row in bundle['facts'] if row['kind']=='column_equality')
    stage=CodexStageAgent('monolithic','synthetic',SimpleNamespace(schema={}),SimpleNamespace(),context=ctx.to_dict('monolithic'))
    assert fact in stage.context['generation_contract']['allowed_hypothesis_supporting_refs']
    def plan(identifier,refs):
        return QueryPlan('synthetic-report',('read captured fields',),ctx.evidence_pack.candidate_schema_refs,(),
            (IdentifierHypothesis('column',identifier,refs,'join_key','low','Static code only','Business mapping unverified'),))
    factory=CodexVariantFactory(SimpleNamespace(),ctx)
    factory._validate_plan(plan('dbo.A.ID',(physical,fact)))
    with pytest.raises(ValueError,match='captured physical'):
        factory._validate_plan(plan('dbo.A.Uncaptured',(physical,fact)))
    with pytest.raises(ValueError,match='physical'):
        factory._validate_plan(plan('dbo.A.ID',(fact,)))


def test_attempt_records_context_summary_separately_from_preflight(migration):
    from report_agent.migration.generation_job import generate_report
    result=generate_report(migration.job,live=True)
    assert result['static_module_evidence']['scope']=='initial_candidate_preflight'
    item=next(iter(json.loads((migration.root/'run/checkpoint.json').read_text(encoding='utf8'))['items'].values()))
    contexts=item['static_module_contexts']
    assert len(contexts)==1
    actual=migration.contexts[0].to_dict('monolithic')['evidence']['static_module_evidence']
    assert contexts[0]['monolithic']['bundle_sha256']==actual['bundle_sha256']
    assert contexts[0]['monolithic']['fact_count']==len(actual['facts'])
    assert contexts[0]['scope']=='prepared_role_context_not_invocation_receipt'
