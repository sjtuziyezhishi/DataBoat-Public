"""Formal scoped preflight and fake generation; zero external model/DB calls."""
from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace
from pathlib import Path

import pytest

from report_agent.evidence.index import EvidenceRecord, NormalizedEvidenceIndex
from report_agent.evidence.retriever import EnterpriseEvidenceRetriever
from report_agent.migration.generation_job import generate_report
from tests.report_agent.test_static_module_generation_handoff import migration


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def scope(migration, **changes):
    index = NormalizedEvidenceIndex.load(migration.root/'index.json')
    index = NormalizedEvidenceIndex(index.version, index.records, index.source_hashes, {**index.config,
        'object_types':{'schema:u9:table:dbo.'+name:kind for name,kind in [('A','table'), ('B','table'), ('AB','view')]}})
    index.save(migration.root/'index.json')
    value = {'version':1, 'report_id':migration.case.job['report_id'],
        'source_sha256':migration.case.job['source_sha256'], 'index_hash':index.index_hash,
        'datasets':{'dataset-001':{'views':['dbo.AB'], 'tables':['dbo.A', 'dbo.B', 'dbo.AB']}}, **changes}
    path = migration.root/'view-scope.json'
    path.write_text(json.dumps(value), encoding='utf8')
    migration.case.job['source_view_scope'] = {'file':path.name, 'sha256':sha(path)}
    migration.case.job['table_budget'] = 3
    migration.case.write()
    return path, value


def test_pinned_low_relevance_families_reserve_existing_table_budget():
    records = []
    for name in ['A', 'B', 'AB', 'stock1', 'stock2', 'stock3']:
        table = 'schema:u9:table:dbo.'+name
        records += [EvidenceRecord(table, 'u9', name, name, '', ('stock',) if name.startswith('stock') else (), (), 'h'),
            EvidenceRecord('schema:u9:column:dbo.'+name+'.ID', 'u9', 'ID', 'ID', table, (), (table,), 'h')]
    index = NormalizedEvidenceIndex(1, tuple(records), {'u9':'h'}, {'origin':'live-u9-catalog', 'live_schema_hash':'h'})
    retriever = EnterpriseEvidenceRetriever(index, {}, retrieval_budget=40, table_budget=3, max_schema_records=6)
    dataset = SimpleNamespace(kind='sql', name='stock', parameters=(), table_refs=('stock',), source_sql='SELECT stock',
        dataset_id='dataset-001', sql_sha256='synthetic')
    original = retriever.retrieve_dataset('r', dataset)
    required = ['schema:u9:table:dbo.'+name for name in ['A', 'B', 'AB']]
    selected = retriever.retrieve_dataset('r', dataset, required_table_refs=required)
    assert {ref for ref in selected.schema_refs if ref.startswith('schema:u9:table:')} == set(required)
    assert len(selected.schema_refs) == 6
    assert selected.snapshot_hash != original.snapshot_hash
    assert retriever.retrieve_dataset('r', dataset) == original
    wider = EnterpriseEvidenceRetriever(index, {}, retrieval_budget=40, table_budget=4, max_schema_records=8)
    filled = wider.retrieve_dataset('r', dataset, required_table_refs=required[:2])
    assert {ref for ref in filled.schema_refs if ref.startswith('schema:u9:table:')} == set(required[:2])|{
        'schema:u9:table:dbo.stock1', 'schema:u9:table:dbo.stock2'}


def test_scoped_preflight_and_attempt0_use_same_complete_refs_and_reviewer_stays_isolated(migration):
    scope(migration)
    preflight = generate_report(migration.job)
    assert migration.runtimes == []
    assert preflight['source_view_scope']['datasets']['dataset-001']['state'] == 'ready'
    assert preflight['evidence_preparation']['dataset-001']['tables'] == 3
    result = generate_report(migration.job, live=True)
    assert result['report_delivered'] and len(migration.contexts) == 1
    checkpoint = json.loads((migration.root/'run/checkpoint.json').read_text())
    assert checkpoint['controls']['source_view_scope']
    expected = set(checkpoint['items']['dataset-001']['schema_refs'])
    assert {'schema:u9:table:dbo.'+name for name in ['A', 'B', 'AB']} <= expected
    visible = migration.contexts[0].to_dict('monolithic')['evidence']
    assert {row['ref_id'] for row in visible['schema_records']} == expected
    assert any(fact['kind'] == 'field_projection' for fact in visible['static_module_evidence']['facts'])
    assert 'static_module_evidence' not in migration.contexts[0].to_dict('reviewer')['evidence']
    count = len(migration.runtimes)
    assert generate_report(migration.job, live=True, resume=True)['input_hash'] == result['input_hash']
    assert len(migration.runtimes) == count


def test_missing_metadata_suppresses_runtime_and_live_still_delivers_complete_cpt(migration):
    path, value = scope(migration)
    index = NormalizedEvidenceIndex.load(migration.root/'index.json')
    index = NormalizedEvidenceIndex(index.version, tuple(row for row in index.records if not row.ref_id.endswith('.BID')),
        index.source_hashes, index.config)
    index.save(migration.root/'index.json')
    value['index_hash'] = index.index_hash
    path.write_text(json.dumps(value), encoding='utf8'); migration.case.job['source_view_scope']['sha256'] = sha(path); migration.case.write()
    preflight = generate_report(migration.job)
    assert preflight['metadata_requests'] and migration.runtimes == []
    result = generate_report(migration.job, live=True)
    assert migration.runtimes == migration.contexts == []
    assert result['report_delivered'] and result['delivery_state'] == 'partial_with_pending'
    assert result['generation_tokens'] == 0 and not result['candidate_generated']
    assert b'name="page"' in Path(result['delivery_file']).read_bytes()
    assert all(row['owner'] == 'framework_manager' and row['requires_company_answer'] is False for row in result['metadata_requests'])


def test_structural_fact_budget_failure_blocks_model_but_keeps_pending_cpt(migration):
    scope(migration)
    migration.case.job['max_schema_records'] = len(NormalizedEvidenceIndex.load(migration.root/'index.json').records)
    migration.case.write()
    result = generate_report(migration.job, live=True)
    assert result['report_delivered'] and migration.runtimes == migration.contexts == []
    assert result['metadata_requests']


def test_changed_scope_cannot_resume_or_replace_paid_artifacts(migration):
    path, value = scope(migration)
    first = generate_report(migration.job, live=True)
    delivery = Path(first['delivery_file'])
    original = delivery.read_bytes()
    path.write_text(json.dumps(value, indent=4), encoding='utf8')
    migration.case.job['source_view_scope']['sha256'] = sha(path); migration.case.write()
    with pytest.raises(ValueError, match='input hash|controls'):
        generate_report(migration.job, live=True, resume=True)
    assert len(migration.runtimes) == 1 and delivery.read_bytes() == original


def test_absent_scope_keeps_original_preflight_shape_and_selection(migration):
    first = generate_report(migration.job)
    assert 'source_view_scope' not in first and 'metadata_requests' not in first
    assert migration.runtimes == []
    assert generate_report(migration.job) == first


def test_expert_scope_cannot_drop_explicit_view_dependency_families(migration, monkeypatch):
    from report_agent.evidence.models import EvidencePack
    from report_agent.evidence.preparation import EvidencePreparationService, EvidencePreparationResult
    scope(migration)
    migration.case.job['preparation'] = 'expert'; migration.case.write()
    def narrow(self, mode, candidates, request):
        selected = tuple(ref for ref in candidates.schema_refs if ref.startswith('schema:u9:table:dbo.A') and ref.endswith('dbo.A')
            or ref.startswith('schema:u9:column:dbo.A.'))
        pack = EvidencePack.from_expert(candidates, selected_schema_refs=selected,
            selected_mapping_refs=(), selected_skill_refs=(), unresolved_questions=(), evidence_refs=())
        return EvidencePreparationResult(mode, candidates, pack, ())
    monkeypatch.setattr(EvidencePreparationService, 'prepare_candidates', narrow)
    result = generate_report(migration.job, live=True)
    assert result['report_delivered'] and len(migration.contexts) == 1
    visible = migration.contexts[0].to_dict('monolithic')['evidence']
    assert {'schema:u9:table:dbo.'+name for name in ['A','B','AB']} <= {row['ref_id'] for row in visible['schema_records']}


def test_missing_scope_only_blocks_its_dataset_preserving_other_authorized_generation(migration):
    raw = (migration.root/'source.cpt').read_bytes()
    original = raw[raw.index(b'<TableData name='):raw.index(b'</TableData>')+len(b'</TableData>')]
    raw = raw.replace(b'</TableDataMap>', original.replace(b'name="detail"', b'name="other"')+b'</TableDataMap>')
    (migration.root/'source.cpt').write_bytes(raw)
    migration.case.job['source_sha256'] = sha(migration.root/'source.cpt')
    path, value = scope(migration)
    index = NormalizedEvidenceIndex.load(migration.root/'index.json')
    index = NormalizedEvidenceIndex(index.version, tuple(row for row in index.records if not row.ref_id.endswith('.BID')),
        index.source_hashes, index.config)
    index.save(migration.root/'index.json')
    value['index_hash'] = index.index_hash
    path.write_text(json.dumps(value), encoding='utf8'); migration.case.job['source_view_scope']['sha256'] = sha(path); migration.case.write()
    result = generate_report(migration.job, live=True)
    assert result['report_delivered'] and len(migration.contexts) == 1
    items = json.loads((migration.root/'run/checkpoint.json').read_text())['items']
    assert items['dataset-001']['error_type'] == 'SourceViewScopeUnavailable'
    assert items['dataset-002']['state'] == 'generated'


@pytest.mark.parametrize('missing', ['view-scope.json','manifest.json','capture.json','index.json'])
def test_unavailable_scoped_metadata_keeps_template_and_frozen_zero_call_resume(migration, missing):
    scope(migration)
    path = migration.root/missing; original = path.read_bytes(); path.unlink()
    preflight = generate_report(migration.job)
    assert preflight['metadata_requests'] and migration.runtimes == []
    result = generate_report(migration.job, live=True)
    assert result['report_delivered'] and migration.runtimes == migration.contexts == []
    assert result['generation_tokens'] == 0 and result['delivery_state'] == 'partial_with_pending'
    assert generate_report(migration.job, live=True, resume=True)['input_hash'] == result['input_hash']
    path.write_bytes(original)
    with pytest.raises(ValueError, match='input hash|controls'):
        generate_report(migration.job, live=True, resume=True)
    assert migration.runtimes == []


def test_pinned_scope_cannot_silently_change_index_through_evidence_feedback(migration):
    scope(migration)
    migration.case.job['evidence_feedback'] = {'enabled':True, 'max_revisions':1,
        'inventory_file':'never-read.json','inventory_sha256':'a'*64}
    migration.case.write()
    with pytest.raises(ValueError, match='source.view.scope|Source view scope|feedback'):
        generate_report(migration.job, live=True)
    assert migration.runtimes == []


def test_framework_and_direct_preflight_bind_same_private_scope_and_final_selection(migration):
    from core.framework import Framework
    from core.semantics import KnowledgeStore
    scope(migration)
    index = NormalizedEvidenceIndex.load(migration.root/'index.json')
    database = migration.root/'synthetic-knowledge.sqlite'
    KnowledgeStore(database)  # local synthetic metadata only; no enterprise DB
    context = {'terms':['ID'], 'source_id':'synthetic', 'organization':'synthetic',
        'schema_sha256':index.source_hashes['u9'], 'on_date':'2026-11-25', 'scope':['field:ID']}
    config = migration.root/'platform.json'; config.write_text(json.dumps(
        {'schema_version':1,'knowledge_db':database.name,'output':'framework-runs'}), encoding='utf8')
    task = migration.root/'task.json'; task.write_text(json.dumps(
        {'application':'report_migration','job':'job.json','knowledge_context':context}), encoding='utf8')
    before = {name:(migration.root/name).read_bytes() for name in ['source.cpt','index.json','view-scope.json','manifest.json','capture.json','job.json']}
    direct = generate_report(migration.job)
    bound = Framework(config).run(task)
    assert bound['source_view_scope'] == direct['source_view_scope']
    assert bound['evidence_preparation'] == direct['evidence_preparation']
    assert bound['source_sha256'] == direct['source_sha256'] and bound['index_hash'] == direct['index_hash']
    dispatched = list((migration.root/'framework-runs/report_migration').glob('*/job.json'))
    assert len(dispatched) == 1
    assert generate_report(dispatched[0]) == bound
    assert migration.runtimes == []
    assert before == {name:(migration.root/name).read_bytes() for name in before}
