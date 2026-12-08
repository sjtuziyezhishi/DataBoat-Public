"""Three real local adapter paths; every model/approval is explicitly synthetic."""
import json
from pathlib import Path

import pytest


def test_real_migration_stage_consumes_scoped_knowledge_without_human_relabelling(tmp_path):
    from core.semantics import KnowledgeStore
    from report_agent.knowledge.migration import retrieve_migration_knowledge
    from report_agent.agents.codex_stage import CodexStageAgent
    store = KnowledgeStore(tmp_path/'knowledge.sqlite')
    saved = store.put(dict(entry_id='synthetic-rule', version=2, term='order code', kind='term',
        reviewer='SYSTEM_TEST_SYNTHETIC', role='it', status='approved', source_id='synthetic',
        organization='DEMO', schema_sha256='a'*64, valid_from='2026-01-01',
        raw_feedback_refs=['SYSTEM_TEST_SYNTHETIC:answer:1'], scope=['field:order_number'],
        content={'rule':'Preserve identifier hyphens'}))
    context = dict(database=store.path, terms=['order code'], source_id='synthetic',
                   organization='DEMO', schema_sha256='a'*64, on_date='2026-11-24',
                   scope=['field:order_number'])
    guides = retrieve_migration_knowledge(context, 'synthetic-migration', record_use=False)['guides']
    stage = CodexStageAgent('monolithic', 'Synthetic fixture; do not invoke a model.', object(), object(),
                            context={'report_id':'synthetic-migration', 'human_guides':guides})
    experience = stage.context['experience']
    guide = experience['human_guides'][0]
    assert guide['status'] == 'verified_scoped_knowledge'
    assert (guide['knowledge_entry_id'], guide['knowledge_version'], guide['knowledge_sha256']) == (
        saved['entry_id'], saved['version'], saved['sha256'])
    assert guide['human_approved'] is False
    assert experience['human_approved'] is False
    assert 'Preserve identifier hyphens' in guide['instruction']


@pytest.mark.parametrize('changes', [dict(knowledge_entry_id=''), dict(knowledge_entry_id=None),
    dict(knowledge_version=True), dict(knowledge_version=0), dict(knowledge_sha256='not-a-fingerprint'),
    dict(human_approved=True), dict(human_approved=None), dict(roles=[]), dict(roles='worker'),
    dict(roles=['worker', 'unknown']), dict(source_refs=[]), dict(source_refs=['']),
    dict(instruction=''), dict(instruction='  '), dict(status='unexpected-status')])
def test_migration_stage_rejects_malformed_semantic_guide_bindings(changes):
    from report_agent.skills import skill_context
    guide = dict(id='semantic:'+'a'*64, report_id='synthetic-migration', roles=['worker'],
        instruction='Synthetic semantic rule', source_refs=['SYSTEM_TEST_SYNTHETIC:1'],
        status='verified_scoped_knowledge', human_approved=False,
        knowledge_entry_id='synthetic-rule', knowledge_version=2, knowledge_sha256='a'*64)
    guide.update(changes)
    with pytest.raises(ValueError):
        skill_context('worker', dict(report_id='synthetic-migration', human_guides=[guide]))


def test_independent_reviewer_does_not_receive_semantic_generation_guides():
    from report_agent.skills import skill_context
    assert skill_context('reviewer', {'human_guides':[{'status':'verified_scoped_knowledge'}]}) == {}


def test_one_private_knowledge_version_reaches_all_three_actual_adapters(tmp_path):
    from core.demo import verify_unified_framework
    result = verify_unified_framework(tmp_path/'fresh')
    assert result['synthetic'] is True
    assert result['enterprise_database_accessed'] is False
    assert result['paid_model_called'] is False
    assert result['human_business_approved'] is False
    assert result['local_source_unchanged'] is True
    assert result['readonly_execution_count'] == 2
    expected = result['shared_entry']
    for app in ('html_reports', 'report_migration', 'data_qa'):
        evidence = result['applications'][app]
        assert evidence['entry_versions'] == [expected]
        assert evidence['receipt']['entries'] == [expected]
        assert evidence['proposed_or_revoked_entries_sent'] == []
    html = result['applications']['html_reports']
    assert html['state'] == 'html_ready' and html['rows'] == 2
    assert 'DEMO-001' in Path(html['html']).read_text(encoding='utf8')
    migration = result['applications']['report_migration']
    assert migration['state'] == 'candidate_generated'
    data = Path(migration['cpt']).read_bytes()
    assert b'dbo.Orders' in data and b'dbo.old_items' not in data
    assert b'name="page"' in data
    qa = result['applications']['data_qa']
    assert qa['state'] == 'answered' and qa['rows'] == 2
    assert qa['snapshot']['rows'][0] == ['DEMO-001', '10000.00']
    assert len(result['stored_use_receipts']) >= 3
    assert json.loads(Path(result['manifest']).read_text(encoding='utf8')) == result


def test_revoked_shared_knowledge_is_absent_in_all_three_new_tasks(tmp_path):
    from core.demo import verify_unified_framework
    result = verify_unified_framework(tmp_path/'fresh', revoke_shared=True)
    assert result['shared_entry_revoked'] is True
    for evidence in result['applications'].values():
        assert evidence['entry_versions'] == []
        assert evidence['receipt'] is None
    assert result['applications']['html_reports']['state'] == 'html_ready'
    assert result['applications']['report_migration']['state'] == 'candidate_generated'
    assert result['applications']['data_qa']['state'] == 'answered'


def test_smoke_requires_fresh_output_and_never_overwrites_prior_artifacts(tmp_path):
    from core.demo import verify_unified_framework
    prior = tmp_path/'prior'
    prior.mkdir()
    marker = prior/'original.txt'
    marker.write_text('keep', encoding='utf8')
    with pytest.raises(FileExistsError):
        verify_unified_framework(prior)
    assert marker.read_text(encoding='utf8') == 'keep'


def test_cli_verification_cannot_disable_assertions_with_optimized_python(tmp_path):
    import subprocess,sys
    root=Path(__file__).resolve().parents[2]
    result=subprocess.run([sys.executable,'-O',str(root/'scripts/verify_unified_framework.py'),'--output',str(tmp_path/'new')],capture_output=True,text=True)
    assert result.returncode!=0
    assert 'without Python -O' in result.stderr
    assert not (tmp_path/'new').exists()
