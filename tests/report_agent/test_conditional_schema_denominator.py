"""Conditional authored schemas disclose denominators, never result values."""
import copy
import subprocess

import pytest

from report_agent.evaluation import conditional_native_schema as evidence
from report_agent.evaluation.result_job import digest, read, run_job, write


def make_job(tmp_path, views=None):
    raw = ('<WorkBook><TableDataMap><TableData name="native_ds"><Query>'
           'SELECT 1 AS n</Query></TableData></TableDataMap></WorkBook>')
    for name in ('candidate', 'reference'):
        (tmp_path / (name + '.cpt')).write_text(raw)
    proof_file = tmp_path / 'schema.json'
    write(proof_file, {'synthetic': True})
    record = {'file': str(proof_file), 'sha256': digest(proof_file)}
    job = {'case_id': 'conditional', 'candidate_cpt': 'candidate.cpt',
           'reference_cpt': 'reference.cpt', 'reference_sha256': digest(tmp_path / 'reference.cpt'),
           'context': {'target_id': 'synthetic', 'data_version': 'fixed',
                       'parameters': {'code': '001', 'optional': None}},
           'views': views or [{'id': 'failed', 'reference_dataset': 'native_ds'}],
           'max_rows': 2, 'executor_command': ['synthetic'],
           'reference_schema_evidence': {'failed': record}}
    path = tmp_path / 'job.json'
    write(path, job)
    return path, job


def proof():
    return {'policy': 'conditional_native_schema_v1',
            'denominator_basis': 'conditional_authored_interface',
            'columns': [{'name': 'id', 'type': 'integer', 'physical_type': 'int'},
                        {'name': 'label', 'type': 'text', 'physical_type': 'nvarchar(30)'}],
            'execution_verified': False, 'values_available': False, 'comparison_authorized': False}


def fail_executor(command, **kwargs):
    raise subprocess.CalledProcessError(7, command)


def test_failure_before_any_receipt_retains_only_conditional_denominator(tmp_path, monkeypatch):
    path, job = make_job(tmp_path)
    calls = []
    def verify(record, **kwargs):
        calls.append((record, kwargs))
        return proof()
    monkeypatch.setattr(evidence, 'verify_schema_evidence', verify)
    monkeypatch.setattr('report_agent.evaluation.result_job.subprocess.run', fail_executor)
    result = run_job(path, tmp_path / 'out', execute=True)
    assert result['state'] == 'execution_failed' and result['failure_stage'] == 'reference_execution'
    assert result['failure']['category'] == 'executor_nonzero_exit'
    assert result['field_score']['expected_fields'] == result['field_score']['known_expected_fields'] == 2
    assert result['field_score']['evaluated_fields'] == result['field_score']['correct_fields'] == 0
    assert result['field_score']['measurement_coverage'] == 0
    assert result['score'] is result['primary_score'] is result['field_score']['accuracy'] is None
    view = result['field_metrics']['views'][0]
    assert view['denominator_basis'] == 'conditional_authored_interface'
    assert all(f['state'] == 'not_comparable' for f in view['fields'])
    assert all(view[key] is False for key in ('execution_verified', 'values_available', 'comparison_authorized'))
    assert not result['human_approved']
    assert calls == [(job['reference_schema_evidence']['failed'], {
        'reference_cpt': tmp_path / 'reference.cpt', 'reference_sha': job['reference_sha256'],
        'dataset': 'native_ds', 'parameters': job['context']['parameters']})]
    assert not (tmp_path / 'out' / 'reference-receipt.json').exists()
    assert not (tmp_path / 'out' / 'candidate-request.json').exists()


def test_mixed_observed_and_conditional_denominators_keep_whole_score_null(tmp_path, monkeypatch):
    path, _ = make_job(tmp_path, [{'id': 'observed'}, {'id': 'failed', 'reference_dataset': 'native_ds'}])
    monkeypatch.setattr(evidence, 'verify_schema_evidence', lambda *a, **k: proof())
    def execute(command, **kwargs):
        request = read(command[-3]); view = request['views'][0]['id']
        if view == 'failed':
            raise subprocess.CalledProcessError(7, command)
        write(command[-1], {'cpt_sha256': request['cpt_sha256'], 'context': request['context'],
            'artifact_role': request['artifact_role'], 'complete': True, 'truncated': False,
            'views': {view: {'columns': [{'name': 'n', 'type': 'integer'}], 'rows': [[1]]}}})
    monkeypatch.setattr('report_agent.evaluation.result_job.subprocess.run', execute)
    result = run_job(path, tmp_path / 'out', execute=True)
    assert result['field_score']['expected_fields'] == 3
    assert result['field_score']['known_expected_fields'] == 3
    assert result['field_score']['correct_fields'] == result['field_score']['evaluated_fields'] == 1
    assert result['field_score']['measurement_coverage'] == pytest.approx(1 / 3)
    assert result['score'] is result['primary_score'] is None
    assert read(tmp_path / 'out' / 'view-0-job.json')['reference_schema_evidence'] == {}
    assert set(read(tmp_path / 'out' / 'view-1-job.json')['reference_schema_evidence']) == {'failed'}


@pytest.mark.parametrize('failure', ['tampered', 'execution_verified', 'values_available', 'comparison_authorized', 'columns'])
def test_invalid_conditional_evidence_cannot_invent_field_count(tmp_path, monkeypatch, failure):
    path, _ = make_job(tmp_path)
    def verify(*args, **kwargs):
        if failure == 'tampered':
            raise ValueError('Changed proof pins')
        value = proof()
        if failure == 'columns': value['columns'][1]['name'] = 'id'
        else: value[failure] = True
        return value
    monkeypatch.setattr(evidence, 'verify_schema_evidence', verify)
    monkeypatch.setattr('report_agent.evaluation.result_job.subprocess.run', fail_executor)
    result = run_job(path, tmp_path / 'out', execute=True)
    assert result['field_score']['known_expected_fields'] == 0
    assert result['field_score']['expected_fields'] is None
    assert result['field_score']['evaluated_fields'] == 0
    assert result['field_score']['accuracy'] is result['score'] is None
    assert result['field_metrics']['views'][0]['fields'] == []


def test_actual_observed_schema_wins_without_verifier_call(tmp_path, monkeypatch):
    path, _ = make_job(tmp_path)
    def verify(*args, **kwargs):
        pytest.fail('Observed schema must not be replaced with authored metadata')
    monkeypatch.setattr(evidence, 'verify_schema_evidence', verify)
    def execute(command, **kwargs):
        request = read(command[-3])
        if request['artifact_role'] == 'candidate': raise subprocess.CalledProcessError(7, command)
        write(command[-1], {'cpt_sha256': request['cpt_sha256'], 'context': request['context'],
            'artifact_role': request['artifact_role'], 'complete': True, 'truncated': False,
            'views': {'failed': {'columns': [{'name': 'observed', 'type': 'decimal'}], 'rows': [['1']]}}})
    monkeypatch.setattr('report_agent.evaluation.result_job.subprocess.run', execute)
    result = run_job(path, tmp_path / 'out', execute=True)
    assert result['field_score']['expected_fields'] == 1
    assert result['field_metrics']['views'][0]['fields'][0]['name'] == 'observed'
    assert result['field_metrics']['views'][0]['denominator_basis'] == 'bound_complete_reference'


@pytest.mark.parametrize('mutation', ['not_map', 'unknown_id', 'extra_columns', 'relative_file', 'sha', 'not_record'])
def test_malformed_pointer_mapping_rejects_before_executor(tmp_path, monkeypatch, mutation):
    path, job = make_job(tmp_path)
    record = copy.deepcopy(job['reference_schema_evidence']['failed'])
    if mutation == 'not_map': job['reference_schema_evidence'] = []
    elif mutation == 'unknown_id': job['reference_schema_evidence'] = {'unknown': record}
    elif mutation == 'extra_columns': job['reference_schema_evidence']['failed']['columns'] = proof()['columns']
    elif mutation == 'relative_file': job['reference_schema_evidence']['failed']['file'] = 'schema.json'
    elif mutation == 'sha': job['reference_schema_evidence']['failed']['sha256'] = 'not-a-sha'
    else: job['reference_schema_evidence']['failed'] = None
    write(path, job)
    def execute(*args, **kwargs): pytest.fail('Malformed proof pointers cannot launch an executor')
    monkeypatch.setattr('report_agent.evaluation.result_job.subprocess.run', execute)
    result = run_job(path, tmp_path / 'out', execute=True)
    assert result['failure_stage'] == 'job_validation'
    assert not result['executor_called']
    assert result['score'] is result['primary_score'] is None
