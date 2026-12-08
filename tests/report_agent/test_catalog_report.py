import pytest
from report_agent.evaluation.catalog_report import summarize_catalog, export_catalog_report
from report_agent.evaluation.result_job import write, digest


def case(key, expected=2, measured=2, correct=1):
    return {'case_id': key, 'generation': {'report_delivered': True, 'candidate_generated': False,
        'generation_tokens': 12, 'usage_complete': False}, 'evaluation': {
        'state': 'failed', 'field_accuracy': 50 if measured == expected else None,
        'field_score': {'expected_fields': expected, 'known_expected_fields': 2,
        'evaluated_fields': measured, 'correct_fields': correct,
        'measurement_coverage': measured / expected if expected else None}}}


def test_full_run_uses_weighted_reference_field_denominator():
    a = case('a'); b = case('b', measured=2, correct=2)
    b['evaluation']['field_accuracy'] = 100
    result = summarize_catalog({'cases': [a, b], 'scheduled_cases': 2})
    assert result['field_accuracy'] == 75
    assert result['reference_fields'] == 4
    assert result['usage_complete'] is False
    assert result['known_generation_tokens'] == 24
    assert result['fully_generated_cases'] == 0


def test_missing_case_denominator_is_not_zero_or_a_success_only_average():
    a = case('a'); b = case('b', expected=None, measured=0, correct=0)
    b['evaluation']['state'] = 'execution_failed'
    result = summarize_catalog({'cases': [a, b]})
    assert result['field_accuracy'] is result['measurement_coverage'] is None
    assert result['reference_fields'] is None
    assert result['known_reference_fields'] == 4
    assert result['evaluated_fields'] == 2
    assert result['cases'][1]['unavailable_views'][0]['state'] == 'execution_failed'


def test_known_denominator_incomplete_values_remain_unscored():
    result = summarize_catalog({'cases': [case('a', measured=0, correct=0)]})
    assert result['reference_fields'] == 2
    assert result['field_accuracy'] is None
    assert result['measurement_coverage'] == 0


def test_parallel_nested_receipts_include_failed_and_undelivered_cases():
    missing = {'case_id': 'b', 'generation_state': 'blocked'}
    result = summarize_catalog({'cases': [{'case_id': 'a', 'result': case('a')},
                                           {'case_id': 'b', 'result': missing}]})
    assert result['scheduled_cases'] == 2
    assert result['delivered_cases'] == 1
    assert result['field_accuracy'] is None


@pytest.mark.parametrize('value', [
    {'cases': [case('a')], 'scheduled_cases': 2},
    {'cases': [case('a'), case('a')]},
    {'cases': [case('a', measured=1, correct=2)]}])
def test_invalid_or_dropped_receipts_are_not_summarized_as_valid(value):
    with pytest.raises(ValueError): summarize_catalog(value)


def test_export_preserves_private_artifact_paths_and_never_overwrites(tmp_path):
    run = tmp_path / 'run'; run.mkdir(); output = tmp_path / 'report'
    candidate = run / 'delivery.cpt'; candidate.write_bytes(b'synthetic CPT receipt test')
    row = case('a'); row['delivered_file'] = str(candidate); row['delivered_sha256'] = digest(candidate)
    write(run / 'summary.json', {'phase': 'complete', 'cases': [row]})
    write(run / 'field-differences.json', [])
    result = export_catalog_report(run, output)
    assert result['field_difference_artifacts'] == [str(run / 'field-differences.json')]
    assert (output / 'report.md').exists() and (output / 'cases.csv').exists()
    with pytest.raises(FileExistsError): export_catalog_report(run, output)


def test_active_run_cannot_export_final_measurements(tmp_path):
    write(tmp_path / 'summary.json', {'phase': 'running', 'cases': [case('a')]})
    with pytest.raises(ValueError, match='terminate'): export_catalog_report(tmp_path, tmp_path / 'report')


def test_delivered_file_is_rechecked_before_report_export(tmp_path):
    row = case('a'); candidate = tmp_path / 'delivery.cpt'; candidate.write_bytes(b'changed')
    row['delivered_file'] = str(candidate); row['delivered_sha256'] = '0' * 64
    write(tmp_path / 'summary.json', {'phase': 'complete', 'cases': [row]})
    with pytest.raises(ValueError, match='fingerprint'):
        export_catalog_report(tmp_path, tmp_path / 'report')
    assert not (tmp_path / 'report').exists()


def test_certified_zero_reference_total_has_no_correctness_score():
    row = case('extra', expected=0, measured=0, correct=0)
    row['evaluation']['field_score']['known_expected_fields'] = 0
    row['evaluation']['field_accuracy'] = None
    result = summarize_catalog({'cases': [row]})
    assert result['state'] == 'no_reference_fields'
    assert result['field_accuracy'] is None
