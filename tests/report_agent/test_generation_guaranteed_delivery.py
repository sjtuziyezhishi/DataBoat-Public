"""Direct generation keeps valid CPT delivery separate from missing evidence."""
import hashlib
from pathlib import Path

import pytest

from report_agent.evaluation.catalog_batch import _index
from report_agent.evaluation.result_job import read, write, digest
from report_agent.evidence.index import EvidenceIndexFingerprintMismatch
from report_agent.migration.generation_job import generate_report
from report_agent.reporting.scoped_queries import query_scopes


RAW = b'<WorkBook><TableDataMap><TableData name="detail"><Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>U8</DatabaseName></Connection><Query>SELECT code FROM old_source</Query></TableData></TableDataMap><Report name="Original"><Cell dsName="detail" columnName="code"/></Report></WorkBook>'


def setup(tmp_path, monkeypatch, raw=RAW):
    source = tmp_path / 'source.cpt'; source.write_bytes(raw)
    index = tmp_path / 'evidence.json'; _index([], {}, live=False).save(index)
    home = tmp_path / 'model-home'; home.mkdir()
    path = tmp_path / 'job.json'
    config = {'report_id': 'guaranteed', 'source_cpt': str(source), 'source_sha256': digest(source),
        'evidence_index': str(index), 'output': str(tmp_path / 'run'), 'target_connection': 'U9',
        'codex_home': str(home), 'architecture': 'monolithic_c', 'preparation': 'planner_direct',
        'model': 'synthetic', 'reasoning': 'medium', 'max_rows': 2000, 'retrieval_budget': 40}
    write(path, config)
    def forbidden(*args, **kwargs): raise AssertionError('This test cannot call the model')
    monkeypatch.setattr('report_agent.agents.codex_exec.CodexExecClient.invoke', forbidden)
    return path, config, source, index


def test_direct_static_workbook_delivers_exact_original_without_new_generation(tmp_path, monkeypatch):
    raw = b'<WorkBook><ReportParameterAttr><Parameter name="company"/></ReportParameterAttr><Report name="Static"><Text>Original content</Text></Report></WorkBook>'
    path, config, source, index = setup(tmp_path, monkeypatch, raw)
    result = generate_report(path, live=True)
    assert result['state'] == 'static_report_delivered'
    assert result['report_delivered'] is True
    assert result['candidate_generated'] is result['model_attempted'] is result['codex_invoked'] is False
    assert result['generation_tokens'] == 0
    assert result['human_approved'] is False
    assert Path(result['delivery_file']).read_bytes() == raw
    assert not (tmp_path / 'run' / 'candidate.cpt').exists()
    manifest = read(Path(result['delivery_file']).parent / 'delivery-status.json')
    assert manifest['delivery_state'] == 'static_template_preserved'
    assert manifest['sql_migration_required'] is False
    assert manifest['all_business_data_implemented'] is False


@pytest.mark.parametrize('evidence', ['missing', 'malformed', 'incomplete'])
def test_unknown_evidence_delivers_safe_pending_with_explicit_manager_task(tmp_path, monkeypatch, evidence):
    path, config, source, index = setup(tmp_path, monkeypatch)
    if evidence == 'missing': index.unlink()
    if evidence == 'malformed': index.write_text('not-json')
    if evidence == 'incomplete': write(index, {'version': 1})
    result = generate_report(path, live=True)
    assert result['report_delivered'] is True
    assert result['candidate_generated'] is False
    assert result['model_attempted'] is False
    assert all('WHERE 1 = 0' in row['source_sql'] for row in query_scopes(Path(result['delivery_file']).read_bytes()))
    tasks = read(Path(result['delivery_file']).parent / 'pending-review.json')['technical_tasks']
    assert any(task['kind'] == 'evidence_index_unavailable' for task in tasks)
    assert all(task['owner'] == 'framework_manager' for task in tasks)


@pytest.mark.parametrize('contract', ['missing', 'unverified', 'partial', 'malformed'])
def test_unknown_source_contract_delivers_pending_without_false_fingerprint_conflict(tmp_path, monkeypatch, contract):
    path, config, source, index = setup(tmp_path, monkeypatch)
    config['source_contracts_file'] = str(tmp_path / 'contracts.json'); write(path, config)
    if contract == 'unverified': write(config['source_contracts_file'], [{'dataset_name': 'detail', 'verified': False}])
    if contract == 'partial': write(config['source_contracts_file'], [])
    if contract == 'malformed': Path(config['source_contracts_file']).write_text('invalid metadata')
    result = generate_report(path, live=True)
    assert result['report_delivered'] is True and result['candidate_generated'] is False
    tasks = read(Path(result['delivery_file']).parent / 'pending-review.json')['technical_tasks']
    assert any(task['kind'] == 'source_contract_unavailable_or_incomplete' for task in tasks)


@pytest.mark.parametrize('kind', ['evidence_hash', 'source_hash', 'query_hash', 'corrupt_cpt'])
def test_explicit_conflicts_and_corrupt_source_still_reject_before_delivery(tmp_path, monkeypatch, kind):
    path, config, source, index = setup(tmp_path, monkeypatch)
    if kind == 'evidence_hash':
        value = read(index); value['index_hash'] = 'conflict'; write(index, value)
    if kind == 'source_hash': config['source_sha256'] = 'conflict'
    if kind == 'query_hash':
        config['source_contracts_file'] = str(tmp_path / 'contracts.json')
        write(config['source_contracts_file'], [{'dataset_name': 'detail', 'verified': True,
            'source_cpt_sha256': digest(source), 'source_sql_sha256': 'conflict', 'columns': ['code']}])
    if kind == 'corrupt_cpt':
        source.write_text('<WorkBook>'); config['source_sha256'] = digest(source)
    write(path, config)
    with pytest.raises(ValueError): generate_report(path, live=True)
    assert not list(tmp_path.rglob('delivery.cpt'))


def test_partial_verified_source_contracts_are_retained_and_frozen(tmp_path, monkeypatch):
    raw = RAW.replace(b'</TableDataMap>', b'<TableData name="second"><Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>U8</DatabaseName></Connection><Query>SELECT label FROM old_other</Query></TableData></TableDataMap>')
    path, config, source, index = setup(tmp_path, monkeypatch, raw)
    config['source_contracts_file'] = str(tmp_path / 'contracts.json')
    write(config['source_contracts_file'], [{'dataset_name': 'detail', 'verified': True,
        'source_cpt_sha256': digest(source), 'source_sql_sha256': hashlib.sha256(b'SELECT code FROM old_source').hexdigest(),
        'columns': ['code']}]); write(path, config)
    result = generate_report(path, live=True)
    controls = read(tmp_path / 'run' / 'checkpoint.json')['controls']
    assert set(controls['source_output_contracts']) == {'detail'}
    assert any(task.get('reason_code') == 'partial_coverage' for task in result['technical_tasks'])
    assert result['report_delivered'] is True
    Path(config['source_contracts_file']).write_text('changed incomplete metadata')
    with pytest.raises(ValueError, match='input hash'):
        generate_report(path, live=True, resume=True)


@pytest.mark.parametrize('invalid', ['path', 'budget', 'target'])
def test_delivery_fallback_does_not_weaken_job_path_budget_or_connection_validation(tmp_path, monkeypatch, invalid):
    path, config, source, index = setup(tmp_path, monkeypatch)
    if invalid == 'path': config['output'] = str(tmp_path)
    if invalid == 'budget': config['table_budget'] = 0
    if invalid == 'target': config['target_connection'] = ''
    write(path, config)
    with pytest.raises(ValueError): generate_report(path, live=True)
    assert not list(tmp_path.rglob('delivery.cpt'))
