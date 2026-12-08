"""Pin native proof artifacts as evidence pointers, never as new authorization."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from report_agent.evaluation.diagnostic_report import export_field_diagnostics


def save(path, value): path.write_text(json.dumps(value), encoding='utf8')
def sha(path): return hashlib.sha256(path.read_bytes()).hexdigest()
def canonical_sha(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def fixture(tmp_path, *, nested=False):
    cpt = tmp_path / 'candidate.cpt'; cpt.write_text('<WorkBook><Report name="synthetic"/></WorkBook>')
    reference = tmp_path / 'reference.cpt'; reference.write_text('<WorkBook><Report name="reference"/></WorkBook>')
    root = tmp_path / 'results'; root.mkdir(); directory = root / 'view-0' if nested else root
    directory.mkdir(exist_ok=True)
    view = {'id': 'logical', 'reference_rows': 2, 'candidate_rows': 2, 'comparison_scope': 'column_multiset_only',
        'fields': [{'name': 'n', 'state': 'incorrect', 'reference_type': 'integer', 'candidate_type': 'integer',
            'matched_cells': 1, 'expected_cells': 2, 'value_accuracy': 50.0}]}
    context = {'target_id': 'synthetic', 'data_version': 'stable', 'parameters': {}}
    table = {'columns': [{'name': 'n', 'type': 'integer'}], 'rows': [[1], [2]]}
    candidate_packet = {'artifact_role': 'candidate', 'cpt_sha256': sha(cpt), 'context': context,
        'complete': True, 'truncated': False, 'views': {'logical': table}}
    result = {'context': context, 'case_id': 'synthetic', 'score': 0.0, 'primary_score': 0.0, 'primary_metric': 'field_accuracy',
        'field_accuracy': 0.0, 'candidate_sha256': sha(cpt), 'reference_sha256': sha(reference),
        'field_metrics': {'views': [view]}, 'field_score': {'correct_fields': 0, 'evaluated_fields': 1, 'expected_fields': 1}}
    if nested: result['view_results'] = [{'view_id': 'logical'}]
    save(root / 'result.json', result)
    certificate = {'policy': 'observed_native_reference_input_and_output_bracket_v1',
        'candidate_cpt_sha256': sha(cpt), 'reference_cpt_sha256': sha(reference), 'view_id': 'logical',
        'context_sha256': canonical_sha(context), 'candidate_receipt_sha256': canonical_sha(candidate_packet),
        'historical_finereport_session_equivalence_verified': False, 'multi_table_atomicity_verified': False,
        'business_correctness_verified': False}
    for role in ['reference', 'reference_after']:
        raw = {'artifact_role': role, 'cpt_sha256': sha(reference), 'comparison_authorized': False, 'context': context,
            'comparison_unavailable_reason': 'provisional_only',
            'execution_provenance': {'logical': {'scratch_reference_replay': {'native_reference_provisional': True}}},
            'complete': True, 'truncated': False, 'views': {'logical': table}}
        save(directory / (role + '-receipt.json'), raw)
        copied = deepcopy(raw); copied.pop('comparison_unavailable_reason'); copied['comparison_authorized'] = True; copied['native_comparison_certification'] = certificate
        save(directory / (role + '-certified-receipt.json'), copied)
    save(directory / 'candidate-receipt.json', candidate_packet)
    save(directory / 'native-reference-certification.json', certificate)
    job = tmp_path / 'job.json'; save(job, {'candidate_cpt': str(cpt), 'candidate_sha256': sha(cpt), 'results': str(root)})
    return job, root, directory


@pytest.mark.parametrize('nested', [False, True])
def test_native_raw_and_certified_artifacts_are_all_pinned_without_auth_promotion(tmp_path, nested):
    job, root, directory = fixture(tmp_path, nested=nested)
    before = {p: p.read_bytes() for p in directory.glob('*.json')}
    report = export_field_diagnostics(job, tmp_path / 'out')
    proof = report['native_reference_provenance'][0]
    assert proof['artifact_set_complete'] is True
    assert proof['certification_recomputed'] is False
    for name in ['reference-receipt.json', 'reference_after-receipt.json',
            'reference-certified-receipt.json', 'reference_after-certified-receipt.json', 'native-reference-certification.json']:
        p = directory / name
        assert report['input_hashes'][str(p)] == sha(p)
        assert proof['artifacts'][name] == {'file': str(p), 'sha256': sha(p)}
    assert proof['reported_certificate_limitations']['multi_table_atomicity_verified'] is False
    assert report['primary_score'] == 0.0 and report['secondary']['observed_value_overlap_accuracy'] == 50.0
    assert report['fields'][0]['comparison_authorized'] is None
    assert report['human_approved'] is False
    assert all(p.read_bytes() == raw for p, raw in before.items())


def test_incomplete_native_artifact_set_is_pinned_as_incomplete_not_authorized(tmp_path):
    job, root, directory = fixture(tmp_path)
    for name in ['reference-certified-receipt.json', 'reference_after-certified-receipt.json']:
        (directory / name).unlink()
    report = export_field_diagnostics(job, tmp_path / 'out')
    proof = report['native_reference_provenance'][0]
    assert proof['artifact_set_complete'] is False and proof['certification_recomputed'] is False
    assert proof['artifacts']['reference-certified-receipt.json'] is None
    assert report['fields'][0]['comparison_authorized'] is None


@pytest.mark.parametrize('field,value', [('candidate_cpt_sha256', '0' * 64),
    ('reference_cpt_sha256', '0' * 64), ('view_id', 'different-logical-view')])
def test_certificate_from_different_artifact_or_view_is_rejected(tmp_path, field, value):
    job, root, directory = fixture(tmp_path)
    path = directory / 'native-reference-certification.json'; packet = json.loads(path.read_text()); packet[field] = value; save(path, packet)
    with pytest.raises(ValueError): export_field_diagnostics(job, tmp_path / 'out')
    assert not (tmp_path / 'out').exists()


def test_certified_reference_file_from_other_cpt_is_rejected(tmp_path):
    job, root, directory = fixture(tmp_path)
    path = directory / 'reference-certified-receipt.json'; packet = json.loads(path.read_text()); packet['cpt_sha256'] = '0' * 64; save(path, packet)
    with pytest.raises(ValueError): export_field_diagnostics(job, tmp_path / 'out')
    assert not (tmp_path / 'out').exists()


def test_embedded_certificate_copy_mismatch_rejects(tmp_path):
    job, root, directory = fixture(tmp_path)
    path = directory / 'reference_after-certified-receipt.json'; packet = json.loads(path.read_text())
    packet['native_comparison_certification']['input_multiset_sha256'] = 'changed'
    save(path, packet)
    with pytest.raises(ValueError): export_field_diagnostics(job, tmp_path / 'out')
    assert not (tmp_path / 'out').exists()


def test_diagnostic_pinning_does_not_call_native_certifier(tmp_path, monkeypatch):
    job, root, directory = fixture(tmp_path)
    def forbidden(*args, **kwargs): pytest.fail('Diagnostic export must not create authorization')
    monkeypatch.setattr('report_agent.evaluation.native_reference.finalize_native_reference_bracket', forbidden)
    report = export_field_diagnostics(job, tmp_path / 'out')
    assert report['native_reference_provenance'][0]['certification_recomputed'] is False
    assert report['primary_metric_recomputed'] is False


def test_missing_certificate_document_keeps_available_copies_explicitly_incomplete(tmp_path):
    job, root, directory = fixture(tmp_path)
    (directory / 'native-reference-certification.json').unlink()
    report = export_field_diagnostics(job, tmp_path / 'out')
    proof = report['native_reference_provenance'][0]
    assert proof['artifacts']['native-reference-certification.json'] is None
    assert proof['artifact_set_complete'] is False and proof['certification_recomputed'] is False
    assert proof['reported_certificate_limitations'] == {}


def test_native_certificate_symlink_is_rejected(tmp_path):
    job, root, directory = fixture(tmp_path)
    path = directory / 'native-reference-certification.json'; actual = tmp_path / 'moved-certificate.json'
    path.rename(actual); path.symlink_to(actual)
    with pytest.raises(ValueError): export_field_diagnostics(job, tmp_path / 'out')
    assert not (tmp_path / 'out').exists()


@pytest.mark.parametrize('mutation', ['view', 'role', 'row', 'complete', 'extra_field'])
def test_certified_copy_may_only_apply_formal_authorization_transformations(tmp_path, mutation):
    job, root, directory = fixture(tmp_path)
    path = directory / 'reference-certified-receipt.json'; copied = json.loads(path.read_text())
    if mutation == 'view': copied['views'] = {'wrong': copied['views']['logical']}
    elif mutation == 'role': copied['artifact_role'] = 'reference_after'
    elif mutation == 'row': copied['views']['logical']['rows'][0][0] = 999
    elif mutation == 'complete': copied['complete'] = False
    else: copied['unapproved_extra_field'] = 'not a formal transformation'
    save(path, copied)
    with pytest.raises(ValueError): export_field_diagnostics(job, tmp_path / 'out')
    assert not (tmp_path / 'out').exists()


def replace_certificate(directory, update):
    path = directory / 'native-reference-certification.json'; certificate = json.loads(path.read_text())
    certificate.update(update); save(path, certificate)
    for name in ['reference-certified-receipt.json', 'reference_after-certified-receipt.json']:
        path = directory / name; packet = json.loads(path.read_text())
        packet['native_comparison_certification'] = certificate; save(path, packet)


@pytest.mark.parametrize('key', ['context_sha256', 'candidate_receipt_sha256'])
def test_matching_certificate_copies_still_bind_actual_context_and_candidate_receipt(tmp_path, key):
    job, root, directory = fixture(tmp_path)
    replace_certificate(directory, {key: '0' * 64})
    with pytest.raises(ValueError): export_field_diagnostics(job, tmp_path / 'out')
    assert not (tmp_path / 'out').exists()


def test_symlinked_child_directory_is_rejected_before_reading_any_child_packet(tmp_path):
    job, root, directory = fixture(tmp_path, nested=True)
    detached = tmp_path / 'detached'; directory.rename(detached); directory.symlink_to(detached, target_is_directory=True)
    with pytest.raises(ValueError): export_field_diagnostics(job, tmp_path / 'out')
    assert not (tmp_path / 'out').exists()


@pytest.mark.parametrize('target', ['results', 'job', 'candidate'])
def test_input_path_alias_is_rejected_before_resolve_erases_symlink(tmp_path, target):
    job, root, directory = fixture(tmp_path)
    alias = tmp_path / 'alias'
    if target == 'job':
        alias.symlink_to(job); job = alias
    elif target == 'results':
        alias.symlink_to(root, target_is_directory=True); config = json.loads(job.read_text()); config['results'] = str(alias); save(job, config)
    else:
        config = json.loads(job.read_text()); alias.symlink_to(config['candidate_cpt']); config['candidate_cpt'] = str(alias); save(job, config)
    with pytest.raises(ValueError): export_field_diagnostics(job, tmp_path / 'out')
    assert not (tmp_path / 'out').exists()


def test_failed_raw_provisional_family_is_retained_as_incomplete_with_no_authorization(tmp_path):
    job, root, directory = fixture(tmp_path)
    for name in ['native-reference-certification.json', 'reference-certified-receipt.json', 'reference_after-certified-receipt.json']:
        (directory / name).unlink()
    result = json.loads((root / 'result.json').read_text()); result.update(primary_score=None, score=None,
        field_accuracy=None, state='execution_failed', failure_stage='native_reference_certification')
    save(root / 'result.json', result)
    report = export_field_diagnostics(job, tmp_path / 'out'); group = report['native_reference_provenance'][0]
    assert group['artifact_set_complete'] is False and group['certification_recomputed'] is False
    assert group['artifacts']['native-reference-certification.json'] is None
    assert report['primary_score'] is None and report['fields'][0]['comparison_authorized'] is None


def test_declared_formal_receipt_hash_is_checked_when_present(tmp_path):
    job, root, directory = fixture(tmp_path)
    result = json.loads((root / 'result.json').read_text()); result['receipt_sha256'] = {'candidate': '0' * 64}
    save(root / 'result.json', result)
    with pytest.raises(ValueError): export_field_diagnostics(job, tmp_path / 'out')
    assert not (tmp_path / 'out').exists()


def test_missing_standalone_document_does_not_allow_disagreeing_embedded_copies(tmp_path):
    job, root, directory = fixture(tmp_path)
    (directory / 'native-reference-certification.json').unlink()
    path = directory / 'reference_after-certified-receipt.json'; packet = json.loads(path.read_text())
    packet['native_comparison_certification']['extra_disagreement'] = True; save(path, packet)
    with pytest.raises(ValueError): export_field_diagnostics(job, tmp_path / 'out')
    assert not (tmp_path / 'out').exists()


def test_actual_blocked_broker_native_failure_shape_is_an_incomplete_family(tmp_path):
    job, root, directory = fixture(tmp_path)
    for path in directory.glob('*.json'):
        if path.name not in {'reference-receipt.json', 'result.json'}: path.unlink()
    path = directory / 'reference-receipt.json'; packet = json.loads(path.read_text())
    packet.pop('views'); packet.pop('execution_provenance'); packet.update(state='blocked', complete=False,
        scratch_reference_replay={'reference_policy': 'native_bound_batch_measured',
            'native_failure_file': '/private/not-opened-by-diagnostics.json', 'native_failure_sha256': '0' * 64})
    save(path, packet)
    path = root / 'result.json'; result = json.loads(path.read_text()); result.update(primary_score=None,
        score=None, field_accuracy=None, state='execution_failed', failure_stage='reference_execution')
    result['field_metrics']['views'][0].update(values_available=False, execution_verified=False,
        comparison_authorized=False, denominator_basis='conditional_authored_interface')
    result['field_metrics']['views'][0]['fields'][0].update(state='not_comparable', matched_cells=None,
        expected_cells=None, value_accuracy=None)
    save(path, result)
    report = export_field_diagnostics(job, tmp_path / 'out'); group = report['native_reference_provenance'][0]
    assert group['view_id'] == 'logical' and group['artifact_set_complete'] is False
    assert group['artifacts']['reference-receipt.json'] is not None
    assert group['artifacts']['candidate-receipt.json'] is None
    assert group['certification_recomputed'] is False and report['primary_score'] is None
    assert report['secondary']['observed_value_overlap_accuracy'] is None
    assert report['fields'][0]['comparison_authorized'] is False


@pytest.mark.parametrize('mismatched_certificate', [False, True])
def test_native_family_requires_formal_result_reference_pin(tmp_path, mismatched_certificate):
    job, root, directory = fixture(tmp_path)
    path = root / 'result.json'; result = json.loads(path.read_text()); result.pop('reference_sha256'); save(path, result)
    if mismatched_certificate: replace_certificate(directory, {'reference_cpt_sha256': '0' * 64})
    with pytest.raises(ValueError, match='reference'):
        export_field_diagnostics(job, tmp_path / 'out')
    assert not (tmp_path / 'out').exists()


def test_legacy_non_native_diagnostics_can_omit_root_reference_pin(tmp_path):
    job, root, directory = fixture(tmp_path)
    for name in ['native-reference-certification.json', 'reference-certified-receipt.json', 'reference_after-certified-receipt.json']:
        (directory / name).unlink()
    for role in ['reference', 'reference_after']:
        path = directory / (role + '-receipt.json'); packet = json.loads(path.read_text())
        packet.pop('execution_provenance'); packet.pop('comparison_authorized'); packet.pop('comparison_unavailable_reason')
        save(path, packet)
    path = root / 'result.json'; result = json.loads(path.read_text()); result.pop('reference_sha256'); save(path, result)
    report = export_field_diagnostics(job, tmp_path / 'out')
    assert report['native_reference_provenance'] == []
    assert report['primary_score'] == result['primary_score'] == 0.0
    assert report['secondary']['observed_value_overlap_accuracy'] == 50.0
