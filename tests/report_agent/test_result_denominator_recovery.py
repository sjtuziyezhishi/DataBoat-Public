"""Reference schema survives unavailable correctness measurements."""
import subprocess

import pytest

from report_agent.evaluation.result_job import _reference_denominator, run_job, read, write


CONTEXT = {'target_id': 'synthetic', 'data_version': 'fixed', 'parameters': {}}


def packet(sha='ref', role='reference'):
    return {'cpt_sha256': sha, 'artifact_role': role, 'context': CONTEXT,
            'complete': True, 'truncated': False, 'views': {'v': {
                'columns': [{'name': 'n', 'type': 'integer'}, {'name': 'label', 'type': 'text'}],
                'rows': [[1, 'original']]}}}


def denominator(receipt, **kwargs):
    return _reference_denominator(receipt, reference_sha='ref', context=CONTEXT,
        views=[{'id': 'v'}], max_rows=2, reason='unavailable', **kwargs)


@pytest.mark.parametrize('mutation', ['sha', 'context', 'role', 'boolean', 'false_false', 'true_true', 'duplicate', 'type', 'row_width', 'row_value', 'overbudget'])
def test_invalid_bound_or_typed_reference_cannot_certify_denominator(mutation):
    value = packet()
    if mutation == 'sha': value['cpt_sha256'] = 'other'
    if mutation == 'context': value['context'] = {**CONTEXT, 'parameters': {'changed': 1}}
    if mutation == 'role': value['artifact_role'] = 'candidate'
    if mutation == 'boolean': value['complete'] = 1
    if mutation == 'false_false': value.update(complete=False, truncated=False)
    if mutation == 'true_true': value.update(complete=True, truncated=True)
    if mutation == 'duplicate': value['views']['v']['columns'][1]['name'] = 'n'
    if mutation == 'type': value['views']['v']['columns'][1]['type'] = 'unknown'
    if mutation == 'row_width': value['views']['v']['rows'] = [[1]]
    if mutation == 'row_value': value['views']['v']['rows'] = [['invalid', 'x']]
    if mutation == 'overbudget': value['views']['v']['rows'] *= 3
    result = denominator(value)
    assert result['known_expected_fields'] == 0
    assert result['expected_field_denominator_complete'] is False
    assert result['field_accuracy'] is None


def test_incomplete_values_retain_only_explicitly_typed_bound_schema():
    value = packet(); value.update(complete=False, truncated=True)
    value['views']['v']['rows'] *= 3  # max_rows+1 sentinel
    result = denominator(value)
    assert result['expected_fields'] == 2
    assert result['views'][0]['denominator_basis'] == 'bound_schema_only_incomplete_values'
    assert result['evaluated_fields'] == result['correct_fields'] == 0
    assert result['field_accuracy'] is None
    value['views']['v']['rows'].append([2, 'too many'])
    assert denominator(value)['expected_field_denominator_complete'] is False


def test_repeated_reference_schema_change_invalidates_denominator_but_values_do_not():
    before = packet(); after = packet(role='reference_after')
    after['views']['v']['rows'] = [[2, 'changed']]
    assert denominator(before, reference_after=after)['expected_fields'] == 2
    after['views']['v']['columns'][1]['name'] = 'different'
    assert denominator(before, reference_after=after)['expected_field_denominator_complete'] is False


def job(tmp_path, views=None):
    raw = '<WorkBook><TableDataMap><TableData name="v"><Query>SELECT 1 AS n</Query></TableData></TableDataMap></WorkBook>'
    for name in ['candidate', 'reference']: (tmp_path / (name + '.cpt')).write_text(raw)
    path = tmp_path / 'job.json'
    write(path, {'case_id': 'synthetic', 'candidate_cpt': 'candidate.cpt', 'reference_cpt': 'reference.cpt',
        'context': CONTEXT, 'views': views or [{'id': 'v'}], 'max_rows': 2, 'executor_command': ['synthetic']})
    return path


def test_candidate_failure_keeps_reference_denominator_without_zero_score(tmp_path, monkeypatch):
    def execute(command, **kwargs):
        request = read(command[-3])
        if request['artifact_role'] == 'candidate': raise subprocess.CalledProcessError(1, command)
        write(command[-1], packet(request['cpt_sha256']))
    monkeypatch.setattr('report_agent.evaluation.result_job.subprocess.run', execute)
    result = run_job(job(tmp_path), tmp_path / 'out', execute=True)
    assert result['state'] == 'execution_failed'
    assert result['field_score']['expected_fields'] == result['field_score']['known_expected_fields'] == 2
    assert result['field_score']['evaluated_fields'] == result['field_score']['correct_fields'] == 0
    assert result['field_score']['measurement_coverage'] == 0
    assert result['primary_score'] is result['field_score']['accuracy'] is None
    assert not (tmp_path / 'out' / 'reference_after-request.json').exists()
    assert result['failure']['skipped_roles'] == ['reference_after']


def test_unstable_reference_has_primary_score_contract_and_known_fields(tmp_path, monkeypatch):
    def execute(command, **kwargs):
        request = read(command[-3]); value = packet(request['cpt_sha256'], request['artifact_role'])
        if request['artifact_role'] == 'reference_after': value['views']['v']['rows'] = [[2, 'changed']]
        write(command[-1], value)
    monkeypatch.setattr('report_agent.evaluation.result_job.subprocess.run', execute)
    result = run_job(job(tmp_path), tmp_path / 'out', execute=True)
    assert result['state'] == 'not_comparable'
    assert result['primary_metric'] == 'value_overlap_accuracy'
    assert result['primary_score'] is None
    assert result['field_score']['known_expected_fields'] == 2
    assert result['field_score']['evaluated_fields'] == 0
    assert 'evaluator_code_sha256' in result
    assert (tmp_path / 'out' / 'field-metrics.json').exists()


def test_aggregate_keeps_known_schema_denominator_and_partial_measurement(tmp_path, monkeypatch):
    def execute(command, **kwargs):
        request = read(command[-3]); key = request['views'][0]['id']; role = request['artifact_role']
        if key == 'bad' and role == 'candidate': raise subprocess.CalledProcessError(1, command)
        value = packet(request['cpt_sha256'], role)
        value['views'] = {key: value['views']['v']}; write(command[-1], value)
    monkeypatch.setattr('report_agent.evaluation.result_job.subprocess.run', execute)
    result = run_job(job(tmp_path, [{'id': 'bad'}, {'id': 'good'}]), tmp_path / 'out', execute=True)
    assert result['field_score']['expected_fields'] == 4
    assert result['field_score']['known_expected_fields'] == 4
    assert result['field_score']['evaluated_fields'] == result['field_score']['correct_fields'] == 2
    assert result['field_score']['measurement_coverage'] == .5
    assert result['primary_score'] is None


def test_final_artifact_mutation_invalidates_previously_aggregated_field_score(tmp_path, monkeypatch):
    def measured(job, candidate, reference, output):
        candidate.write_bytes(candidate.read_bytes() + b'<!-- changed -->')
        return {'state': 'passed', 'score': 100, 'field_accuracy': 100,
                'field_metrics': {'expected_fields': 2, 'correct_fields': 2, 'evaluated_fields': 2,
                                  'expected_field_denominator_complete': True}}
    monkeypatch.setattr('report_agent.evaluation.result_job._execute_views_independently', measured)
    result = run_job(job(tmp_path, [{'id': 'v'}, {'id': 'w'}]), tmp_path / 'out', execute=True)
    assert result['state'] == 'execution_failed'
    assert result['score'] is result['field_accuracy'] is result['primary_score'] is None
    assert result['field_score']['correct_fields'] == result['field_score']['evaluated_fields'] == 0


def test_invalid_multi_view_context_still_saves_safe_failure(tmp_path):
    path = job(tmp_path, [{'id': 'v'}, {'id': 'w'}]); config = read(path)
    del config['context']; write(path, config)
    result = run_job(path, tmp_path / 'out', execute=True)
    assert result['state'] == 'execution_failed'
    assert result['primary_score'] is None
    assert (tmp_path / 'out' / 'result.json').exists()
