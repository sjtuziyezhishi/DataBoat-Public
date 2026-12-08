"""Secondary diagnostics explain strict scores without changing the benchmark."""
import copy
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from report_agent.evaluation.diagnostic_report import (
    derive_source_scope, preregister_source_scope, export_field_diagnostics,
)


def save(path, value):
    path.write_text(json.dumps(value), encoding='utf8')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fixture(tmp_path, *, fields=None, view_changes=None):
    source = tmp_path / 'source.cpt'
    source.write_text('<WorkBook><TableDataMap><TableData name="main"><Query>SELECT private FROM T</Query></TableData>'
        '<TableData name="choices"><Query>SELECT private FROM T</Query></TableData></TableDataMap>'
        '<Report name="Page"><Attributes dsName="main" columnName="amount"/></Report>'
        '<ReportParameterAttr><Attributes dsName="choices" columnName="code"/></ReportParameterAttr></WorkBook>')
    candidate = tmp_path / 'candidate.cpt'; candidate.write_bytes(source.read_bytes())
    pointer = preregister_source_scope(source, sha(source), tmp_path / 'scope.json')
    results = tmp_path / 'results'; results.mkdir()
    view = {'id': 'logical', 'comparison_scope': 'column_multiset_only', 'reference_rows': 2,
        'candidate_rows': 2, 'fields': fields or [{'name': 'amount', 'state': 'incorrect',
        'reference_type': 'decimal', 'candidate_type': 'decimal', 'matched_cells': 1,
        'expected_cells': 2, 'value_accuracy': 50.0}]}
    view.update(view_changes or {})
    result = {'case_id': 'synthetic', 'state': 'failed', 'score': 0.0, 'primary_score': 0.0,
        'primary_metric': 'field_accuracy', 'field_accuracy': 0.0,
        'candidate_sha256': sha(candidate), 'field_score': {'expected_fields': len(view['fields']),
        'evaluated_fields': len(view['fields']), 'correct_fields': 0, 'accuracy': 0.0},
        'field_metrics': {'views': [view]}, 'human_approved': False}
    save(results / 'result.json', result)
    job = tmp_path / 'job.json'
    save(job, {'candidate_cpt': str(candidate), 'candidate_sha256': sha(candidate),
        'results': str(results), 'source_scope': pointer,
        'views': [{'id': 'logical', 'source_dataset': 'main'}]})
    return job, results, result, source


def test_source_registration_contains_bindings_and_roles_without_sql(tmp_path):
    job, _, _, source = fixture(tmp_path)
    scope = derive_source_scope(source, sha(source))
    assert scope['source_sha256'] == sha(source)
    assert scope['datasets'][0]['sheet_reference_observed'] is True
    assert scope['datasets'][1]['parameter_reference_observed'] is True
    assert scope['fields'][0]['column_name'] == 'amount'
    assert 'SELECT private' not in json.dumps(scope)
    assert scope['no_structured_reference_is_unused_proof'] is False
    assert scope['business_equivalence_verified'] is False
    assert scope['alternative_score_defined'] is False


def test_partial_cell_overlap_does_not_change_zero_primary(tmp_path):
    job, results, result, _ = fixture(tmp_path)
    before = (results / 'result.json').read_bytes()
    report = export_field_diagnostics(job, tmp_path / 'out')
    assert report['primary_score'] == 0.0
    assert report['strict_result_score'] == 0.0
    assert report['secondary']['observed_value_overlap_accuracy'] == 50.0
    field = report['fields'][0]
    assert field['source_binding_alignment'] == 'exact_source_field_binding_observed'
    assert field['candidate_field_present'] is True
    assert field['state'] == 'incorrect' and field['value_accuracy'] == 50.0
    assert field['record_association_verified'] is False
    assert (results / 'result.json').read_bytes() == before
    assert report['human_approved'] is False
    assert (tmp_path / 'out/fields.csv').is_file()


def test_unknown_and_empty_measurements_stay_null(tmp_path):
    fields = [{'name': 'amount', 'state': 'not_comparable', 'reference_type': 'decimal',
        'reason': 'reference_execution_failed'}]
    job, _, _, _ = fixture(tmp_path, fields=fields,
        view_changes={'denominator_basis': 'conditional_authored_interface',
            'values_available': False, 'comparison_authorized': False, 'execution_verified': False})
    report = export_field_diagnostics(job, tmp_path / 'out')
    f = report['fields'][0]
    assert f['matched_cells'] is f['expected_cells'] is f['value_accuracy'] is None
    assert f['candidate_field_present'] is None
    assert report['secondary']['observed_value_overlap_accuracy'] is None
    assert f['comparison_authorized'] is False


def test_auxiliary_and_unbound_fields_are_diagnostics_not_removed(tmp_path):
    job, _, _, _ = fixture(tmp_path, fields=[
        {'name': 'code', 'state': 'missing', 'reference_type': 'text', 'matched_cells': 0,
         'expected_cells': 2, 'value_accuracy': 0.0},
        {'name': 'unbound', 'state': 'incorrect', 'reference_type': 'text', 'candidate_type': 'text',
         'matched_cells': 1, 'expected_cells': 2, 'value_accuracy': 50.0}])
    config = json.loads(job.read_text()); config['views'][0]['source_dataset'] = 'choices'; save(job, config)
    report = export_field_diagnostics(job, tmp_path / 'out')
    assert len(report['fields']) == 2
    assert report['fields'][0]['source_dataset_role'] == 'parameter_binding_observed'
    assert report['fields'][0]['candidate_field_present'] is False
    assert report['fields'][1]['source_binding_alignment'] == 'no_exact_structured_field_binding_observed'
    assert report['score_scope_modified'] is False


@pytest.mark.parametrize('mutation', ['scope_columns', 'scope_path', 'candidate', 'result_pin', 'mapping'])
def test_pin_or_scope_tampering_rejects(tmp_path, mutation):
    job, results, _, source = fixture(tmp_path)
    config = json.loads(job.read_text())
    if mutation == 'scope_columns':
        p = Path(config['source_scope']['file']); v = json.loads(p.read_text()); v['fields'] = []; save(p, v)
        config['source_scope']['sha256'] = sha(p)
    elif mutation == 'scope_path': config['source_scope']['file'] = 'scope.json'
    elif mutation == 'candidate': Path(config['candidate_cpt']).write_text('changed')
    elif mutation == 'result_pin':
        v = json.loads((results / 'result.json').read_text()); v['candidate_sha256'] = '0' * 64; save(results / 'result.json', v)
    else: config['views'].append(copy.deepcopy(config['views'][0]))
    save(job, config)
    with pytest.raises(ValueError): export_field_diagnostics(job, tmp_path / 'out')
    assert not (tmp_path / 'out').exists()


def test_no_registration_does_not_guess_source_name_mapping(tmp_path):
    job, _, _, _ = fixture(tmp_path)
    config = json.loads(job.read_text()); config.pop('source_scope'); config.pop('views'); save(job, config)
    report = export_field_diagnostics(job, tmp_path / 'out')
    assert report['fields'][0]['source_binding_alignment'] == 'source_scope_not_registered'
    assert report['source_scope_temporal_order_verified'] is False


def test_empty_registered_field_interface_is_not_value_overlap(tmp_path):
    job, _, _, _ = fixture(tmp_path, fields=[{'name': 'amount', 'state': 'correct',
        'reference_type': 'decimal', 'candidate_type': 'decimal', 'matched_cells': 0,
        'expected_cells': 0, 'value_accuracy': None}], view_changes={'reference_rows': 0, 'candidate_rows': 0})
    report = export_field_diagnostics(job, tmp_path / 'out')
    assert report['secondary']['observed_value_overlap_accuracy'] is None


def test_cli_exports_file_only_in_new_directory(tmp_path):
    job, _, _, _ = fixture(tmp_path)
    script = Path(__file__).resolve().parents[2] / 'scripts/export_field_diagnostics.py'
    command = [sys.executable, str(script), '--job', str(job), '--output', str(tmp_path / 'out')]
    first = subprocess.run(command, capture_output=True, text=True)
    assert first.returncode == 0, first.stderr
    assert json.loads(first.stdout)['database_accessed'] is False
    assert subprocess.run(command, capture_output=True).returncode != 0


def test_unkeyed_equal_columns_do_not_imply_record_equivalence(tmp_path):
    job, results, _, _ = fixture(tmp_path, fields=[{'name': 'amount', 'state': 'correct',
        'reference_type': 'decimal', 'candidate_type': 'decimal', 'matched_cells': 2,
        'expected_cells': 2, 'value_accuracy': 100.0}])
    value = json.loads((results / 'result.json').read_text())
    value.update(primary_score=100.0, field_accuracy=100.0, score=0.0)
    save(results / 'result.json', value)
    report = export_field_diagnostics(job, tmp_path / 'out')
    assert report['primary_score'] == 100.0 and report['strict_result_score'] == 0.0
    assert report['fields'][0]['record_association_verified'] is False
    assert report['secondary']['observed_value_overlap_accuracy'] == 100.0


def test_partial_measurement_overlap_remains_observed_only(tmp_path):
    fields = [{'name': 'amount', 'state': 'incorrect', 'reference_type': 'decimal',
        'candidate_type': 'decimal', 'matched_cells': 3, 'expected_cells': 4, 'value_accuracy': 75.0},
        {'name': 'unknown', 'state': 'not_comparable', 'reference_type': 'text',
         'reason': 'original_reference_failed'}]
    job, results, _, _ = fixture(tmp_path, fields=fields)
    value = json.loads((results / 'result.json').read_text()); value['primary_score'] = None
    save(results / 'result.json', value)
    report = export_field_diagnostics(job, tmp_path / 'out')
    assert report['primary_score'] is None
    assert report['secondary']['observed_value_overlap_accuracy'] == 75.0
    assert report['secondary']['fields_with_cell_measurements'] == 1
    assert report['fields'][1]['value_accuracy'] is None


def test_candidate_receipt_presence_and_complete_relation_row_weights(tmp_path):
    job, results, _, _ = fixture(tmp_path)
    config = json.loads(job.read_text())
    save(results / 'candidate-receipt.json', {'cpt_sha256': config['candidate_sha256'],
        'views': {'logical': {'columns': [{'name': 'amount', 'type': 'decimal'},
            {'name': 'extra', 'type': 'text'}], 'rows': [['1.0', 'x']], 'row_multiplicities': [7]}}})
    value = json.loads((results / 'result.json').read_text()); value['field_metrics']['views'][0].pop('candidate_rows')
    save(results / 'result.json', value)
    report = export_field_diagnostics(job, tmp_path / 'out')
    assert report['fields'][0]['candidate_rows'] == 7
    assert report['fields'][0]['observed_candidate_type'] == 'decimal'
    assert report['fields'][0]['candidate_field_present'] is True


@pytest.mark.parametrize('change', ['too_many_matches', 'negative_cells', 'nan', 'wrong_ratio'])
def test_invalid_secondary_metrics_reject_without_inventing_values(tmp_path, change):
    job, results, _, _ = fixture(tmp_path)
    value = json.loads((results / 'result.json').read_text()); f = value['field_metrics']['views'][0]['fields'][0]
    if change == 'too_many_matches': f['matched_cells'] = 3
    elif change == 'negative_cells': f['expected_cells'] = -1
    elif change == 'nan': f['value_accuracy'] = float('nan')
    else: f['value_accuracy'] = 99
    save(results / 'result.json', value)
    with pytest.raises(ValueError): export_field_diagnostics(job, tmp_path / 'out')
    assert not (tmp_path / 'out').exists()


def test_candidate_receipt_from_other_artifact_is_rejected(tmp_path):
    job, results, _, _ = fixture(tmp_path)
    save(results / 'candidate-receipt.json', {'cpt_sha256': '0' * 64, 'views': {}})
    with pytest.raises(ValueError): export_field_diagnostics(job, tmp_path / 'out')


def test_source_only_registration_cli_prints_no_sql_or_bindings(tmp_path):
    _, _, _, source = fixture(tmp_path)
    script = Path(__file__).resolve().parents[2] / 'scripts/export_field_diagnostics.py'
    command = [sys.executable, str(script), '--preregister-source', str(source),
        '--source-sha256', sha(source), '--output', str(tmp_path / 'newscope.json')]
    process = subprocess.run(command, capture_output=True, text=True)
    assert process.returncode == 0
    assert 'private' not in process.stdout and 'SELECT' not in process.stdout
    assert json.loads(process.stdout)['business_equivalence_verified'] is False
