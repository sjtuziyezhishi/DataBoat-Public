"""Independent regression checks for retaining implementation and honest pending."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace as N

import pytest

from report_agent.evidence.index import EvidenceRecord, NormalizedEvidenceIndex
from report_agent.ingestion.cpt_dependencies import audit_cpt_dependencies
from report_agent.migration.cpt_case import load_private_cpt_case
from report_agent.migration.generation_job import generate_report
from report_agent.reporting.partial_delivery import deliver_partial_report


def inputs(tmp_path):
    raw = b'<WorkBook><TableDataMap><TableData name="detail"><Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>U8</DatabaseName></Connection><Query>SELECT TOP 10 code AS code FROM dbo.old_items</Query></TableData></TableDataMap><Report name="page"><Attributes dsName="detail" columnName="code"/></Report></WorkBook>'
    source = tmp_path / 'source.cpt'; source.write_bytes(raw)
    refs = ('schema:u9:table:dbo.new_items', 'schema:u9:column:dbo.new_items.code')
    index = NormalizedEvidenceIndex(1, tuple(EvidenceRecord(ref, 'u9', 'new_items' if i == 0 else 'code', 'items',
        '' if i == 0 else refs[0], ('items', 'code'), (), 'fixture') for i, ref in enumerate(refs)), {'u9': 'fixture'}, {})
    index.save(tmp_path / 'index.json')
    return source, raw, refs


def valid_synthetic_transport(path):
    """Constructor-valid metadata only; tests mock every transport operation."""
    data=json.dumps({'base_url':'http://127.0.0.1:1/decision',
        'connection_name':'TEST_READONLY','database':'fixture',
        'credentials_file':'never-open-private-credentials.json'},sort_keys=True).encode('utf8')
    path.write_bytes(data)
    return data


def test_safe_sql_with_unresolved_evidence_is_delivered_but_remains_pending(tmp_path):
    source, raw, refs = inputs(tmp_path)
    case = load_private_cpt_case(source, report_id='review')
    output = tmp_path / 'delivery'; output.mkdir()
    items = {'dataset-001': {'state': 'generated', 'sql': 'SELECT TOP (10) code AS code FROM dbo.new_items',
        'evidence_feedback': {'attempts': [{}], 'revisions': [], 'pending_gap_decision': {
            'conditions': [{'code': 'status_semantics_unverified', 'business_approved': False}]}}}}
    result = deliver_partial_report(raw, case.datasets, audit_cpt_dependencies(source), items, {},
        {'max_rows': 10, 'target_connection': 'TARGET_READONLY'}, output, refs)
    delivered = Path(result['delivery_file'])
    assert b'dbo.new_items' in delivered.read_bytes() and b'WHERE 1 = 0' not in delivered.read_bytes()
    manifest = json.loads((delivered.parent / 'delivery-status.json').read_text())
    assert manifest['all_business_data_implemented'] is False
    assert 'dataset-001' in manifest['pending_dataset_ids']
    assert manifest['delivery_state'] == 'partial_with_pending'


def test_owned_feedback_connector_closed_when_client_construction_fails(tmp_path, monkeypatch):
    source, raw, refs = inputs(tmp_path)
    inventory = tmp_path / 'inventory.json'; inventory.write_text(json.dumps({'rows': [
        {'TABLE_SCHEMA': 'dbo', 'TABLE_NAME': 'new_items', 'TABLE_TYPE': 'BASE TABLE'}]}))
    valid_synthetic_transport(tmp_path / 'unused-private-config.json')
    closed = []
    transport = N(preflight=lambda: None, close=lambda: closed.append(True))
    opened=[];startup_attempts=[]
    def open_transport(path):opened.append(path);return transport
    monkeypatch.setattr('report_agent.evaluation.catalog_batch._transport',open_transport)
    def fail_client(*a, **kw):
        startup_attempts.append(True)
        raise RuntimeError('synthetic client constructor failed')
    monkeypatch.setattr('report_agent.migration.generation_job.CodexExecClient', fail_client)
    job = {'report_id': 'review', 'source_cpt': str(source), 'source_sha256': hashlib.sha256(raw).hexdigest(),
        'evidence_index': str(tmp_path / 'index.json'), 'output': str(tmp_path / 'run'),
        'target_connection': 'TARGET_READONLY', 'codex_home': str(tmp_path / 'auth'), 'architecture': 'monolithic_c',
        'preparation': 'planner_direct', 'model': 'gpt-6.1-sol', 'reasoning': 'medium', 'max_rows': 10,
        'retrieval_budget': 20, 'evidence_feedback': {'enabled': True, 'max_revisions': 2,
            'inventory_file': str(inventory), 'inventory_sha256': hashlib.sha256(inventory.read_bytes()).hexdigest(),
            'transport_config': str(tmp_path / 'unused-private-config.json')}}
    path = tmp_path / 'job.json'; path.write_text(json.dumps(job))
    result=generate_report(path,live=True)
    assert result['report_delivered'] and Path(result['delivery_file']).is_file()
    assert not result['model_attempted'] and not result['codex_invoked']
    assert result['generation_tokens']==0 and not result['human_approved']
    assert startup_attempts==[True] and len(opened)==1 and closed==[True]
    assert generate_report(path,live=True,resume=True)==result
    assert startup_attempts==[True] and len(opened)==1 and closed==[True]


def test_successful_expert_usage_survives_later_generation_failure(tmp_path, monkeypatch):
    from report_agent.agents.base import RetryableGenerationError
    from report_agent.domain.artifacts import ModelUsage
    from report_agent.evidence.models import EvidencePack
    source, raw, refs = inputs(tmp_path)
    def prepare(self, mode, candidates, request):
        return N(pack=EvidencePack.for_planner_direct(candidates), total_tokens=7,
                 usages=(ModelUsage('data_expert', 3, 4, 'synthetic'),), usage_complete=True)
    monkeypatch.setattr('report_agent.migration.generation_job.EvidencePreparationService.prepare_candidates', prepare)
    def fail(*a):
        raise RetryableGenerationError('synthetic generated candidate rejected',
            usage=ModelUsage('monolithic', 2, 3, 'synthetic'))
    monkeypatch.setattr('report_agent.migration.generation_job.CodexVariantFactory',
        lambda *a: N(build=lambda architecture: N(run=fail)))
    job = {'report_id': 'review', 'source_cpt': str(source), 'source_sha256': hashlib.sha256(raw).hexdigest(),
        'evidence_index': str(tmp_path / 'index.json'), 'output': str(tmp_path / 'run'),
        'target_connection': 'TARGET_READONLY', 'codex_home': str(tmp_path / 'auth'), 'architecture': 'monolithic_c',
        'preparation': 'expert', 'model': 'gpt-6.1-sol', 'reasoning': 'medium', 'max_rows': 10,
        'retrieval_budget': 20}
    path = tmp_path / 'job.json'; path.write_text(json.dumps(job))
    result = generate_report(path, live=True)
    assert result['generation_tokens'] == 5
    assert result['preparation_tokens'] == 7
    assert result['generation_tokens'] + result['preparation_tokens'] == 12


def test_feedback_resume_returns_terminal_delivery_without_overwriting_attempts(tmp_path, monkeypatch):
    source, raw, refs = inputs(tmp_path)
    config=tmp_path/'transport.json';original_config_bytes=valid_synthetic_transport(config)
    monkeypatch.setattr('report_agent.evaluation.catalog_batch._transport',
        lambda path: N(preflight=lambda: None, close=lambda: None))
    inventory = tmp_path / 'inventory.json'; inventory.write_text(json.dumps({'rows': [
        {'TABLE_SCHEMA': 'dbo', 'TABLE_NAME': 'new_items', 'TABLE_TYPE': 'BASE TABLE'}]}))
    calls=[];startup_attempts=[];model_invocations=[]
    class OfflineClient:
        def __init__(self,config):self.config=config;startup_attempts.append(True)
        def invoke(self,*a,**kw):
            model_invocations.append(True)
            pytest.fail('Synthetic feedback review cannot invoke a model provider')
    monkeypatch.setattr('report_agent.migration.generation_job.CodexExecClient',OfflineClient)
    def fail(*a):
        calls.append(True)
        raise RuntimeError('synthetic terminal model failure')
    monkeypatch.setattr('report_agent.migration.generation_job.CodexVariantFactory',
        lambda *a: N(build=lambda architecture: N(run=fail)))
    job = {'report_id': 'review', 'source_cpt': str(source), 'source_sha256': hashlib.sha256(raw).hexdigest(),
        'evidence_index': str(tmp_path / 'index.json'), 'output': str(tmp_path / 'run'),
        'target_connection': 'TARGET_READONLY', 'codex_home': str(tmp_path / 'auth'), 'architecture': 'monolithic_c',
        'preparation': 'planner_direct', 'model': 'gpt-6.1-sol', 'reasoning': 'medium', 'max_rows': 10,
        'retrieval_budget': 20, 'evidence_feedback': {'enabled': True, 'max_revisions': 2,
            'inventory_file': str(inventory), 'inventory_sha256': hashlib.sha256(inventory.read_bytes()).hexdigest(),
            'transport_config': str(config)}}
    path = tmp_path / 'job.json'; path.write_text(json.dumps(job))
    first = generate_report(path, live=True)
    journal = tmp_path / 'run/evidence-feedback/dataset-001/generation-attempts.json'
    before = journal.read_bytes()
    second = generate_report(path, live=True, resume=True)
    assert calls==[True] and startup_attempts==[True] and model_invocations==[]
    assert second == first and journal.read_bytes() == before
    changed=json.loads(original_config_bytes);changed['database']='changed_fixture'
    config.write_text(json.dumps(changed))
    with pytest.raises(ValueError,match='checkpoint (?:input hash|controls)'):
        generate_report(path, live=True, resume=True)
    assert calls==[True] and startup_attempts==[True] and model_invocations==[] and journal.read_bytes()==before
    config.write_bytes(original_config_bytes)
    # An uncertain interrupted run must not destroy the original revision journal.
    (tmp_path / 'run/result.json').unlink()
    with pytest.raises(ValueError, match='new output'):
        generate_report(path, live=True, resume=True)
    assert calls==[True] and startup_attempts==[True] and model_invocations==[] and journal.read_bytes()==before
