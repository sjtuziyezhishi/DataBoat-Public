"""File-only explanations of unchanged strict field scores.

Source bindings are a separately pinned structural inventory. They never remove
reference fields, create alternative scores or establish business equivalence.
These evaluator-only exports must not be supplied to generation agents.
"""
from copy import deepcopy
import csv
import hashlib
import json
import math
from pathlib import Path

from report_agent.ingestion.cpt_dependencies import audit_cpt_dependencies


_LIMIT = 64 * 1024 * 1024


def _checked_path(path):
    path = Path(path)
    if not path.is_absolute() or any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError('Absolute diagnostic input without symlink ancestors required')
    return path


def _resolve(path, base=None):
    path = Path(path)
    if not path.is_absolute(): path = (Path.cwd() if base is None else Path(base)) / path
    # Check before resolve: resolving first would erase a symlinked input alias.
    return _checked_path(path).resolve()


def _canonical_sha(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    return hashlib.sha256(data).hexdigest()


def _raw(path):
    path = _checked_path(path)
    if not path.is_file() or path.stat().st_size > _LIMIT:
        raise ValueError('Absolute bounded regular diagnostic input required')
    with path.open('rb') as handle:
        data = handle.read(_LIMIT + 1)
    if len(data) > _LIMIT: raise ValueError('Diagnostic input exceeds byte budget')
    return data


def _sha(path):
    return hashlib.sha256(_raw(path)).hexdigest()


def _read(path):
    return json.loads(_raw(path).decode('utf-8-sig'))


def _write(path, value):
    with Path(path).open('x', encoding='utf8') as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write('\n')


def derive_source_scope(source_cpt, expected_sha):
    """Derive only authored structured bindings, without result or gold input."""
    source = _resolve(source_cpt)
    if _sha(source) != expected_sha: raise ValueError('Source CPT fingerprint mismatch')
    audit = audit_cpt_dependencies(source)
    if audit['source_sha256'] != expected_sha: raise ValueError('Source changed during binding audit')
    datasets = []
    for definition in audit['definitions']:
        refs = [ref for ref in audit['references'] if ref['name'] == definition['name']]
        datasets.append({**definition,
            'sheet_reference_observed': any(ref['scope'] == 'sheet' for ref in refs),
            'parameter_reference_observed': any(ref['scope'] == 'parameters' for ref in refs)})
    return {'policy': 'source-structured-binding-inventory-v1', 'source_cpt': str(source),
            'source_sha256': expected_sha, 'datasets': datasets,
            'fields': audit['field_references'], 'references': audit['references'],
            'duplicate_definition_names': audit['duplicate_definition_names'],
            'unresolved_reference_names': audit['unresolved_reference_names'],
            'limitations': audit['limitations'], 'no_structured_reference_is_unused_proof': False,
            'business_equivalence_verified': False, 'alternative_score_defined': False,
            'database_accessed': False, 'model_called': False}


def preregister_source_scope(source_cpt, expected_sha, output):
    """Write a new source-only inventory; caller records its hash before scoring.

    This command does not attest when an evaluation occurred. The frozen
    evaluator job/control must retain the pointer to prove preregistration order.
    """
    output = _resolve(output)
    value = derive_source_scope(source_cpt, expected_sha)
    _write(output, value)
    return {'file': str(output), 'sha256': _sha(output)}


def _source_registration(record):
    if (not isinstance(record, dict) or set(record) != {'file', 'sha256'}
            or not isinstance(record['file'], str) or not Path(record['file']).is_absolute()
            or _sha(record['file']) != record['sha256']):
        raise ValueError('Pinned absolute source scope pointer required')
    value = _read(record['file'])
    expected = derive_source_scope(value['source_cpt'], value['source_sha256'])
    if value != expected: raise ValueError('Source binding inventory changed')
    return value


def _mapping(views, scope):
    if views is None: return {}
    if not isinstance(views, list): raise ValueError('Explicit source view mapping required')
    result = {}
    names = {row['name'] for row in scope['datasets']} if scope else set()
    for row in views:
        if (not isinstance(row, dict) or set(row) != {'id', 'source_dataset'}
                or not isinstance(row['id'], str) or not row['id'] or row['id'] in result
                or row['source_dataset'] is not None and row['source_dataset'] not in names):
            raise ValueError('Unique logical view and exact source dataset required')
        result[row['id']] = row['source_dataset']
    return result


def _alignment(scope, dataset, field):
    if scope is None:
        return {'source_dataset_role': 'unknown', 'source_binding_alignment': 'source_scope_not_registered'}
    if dataset is None:
        return {'source_dataset_role': 'unknown', 'source_binding_alignment': 'logical_view_source_mapping_not_registered'}
    definitions = [row for row in scope['datasets'] if row['name'] == dataset]
    if len(definitions) != 1 or dataset in scope['duplicate_definition_names']:
        return {'source_dataset_role': 'ambiguous', 'source_binding_alignment': 'ambiguous_source_dataset'}
    definition = definitions[0]
    role = ('sheet_and_parameter_bindings_observed' if definition['sheet_reference_observed'] and definition['parameter_reference_observed']
            else 'sheet_binding_observed' if definition['sheet_reference_observed']
            else 'parameter_binding_observed' if definition['parameter_reference_observed']
            else 'no_structured_reference_observed_not_proof_unused')
    exact = [row for row in scope['fields'] if row['name'] == dataset and row['column_name'] == field
             and row['resolution'] == 'resolved']
    return {'source_dataset': dataset, 'source_dataset_role': role,
            'source_binding_alignment': 'exact_source_field_binding_observed' if exact else 'no_exact_structured_field_binding_observed',
            'source_field_binding_locations': deepcopy(exact)}


def _receipt_locations(results, result):
    children = result.get('view_results')
    if isinstance(children, list):
        return [(_checked_path(results / ('view-' + str(i))), child.get('view_id'), child)
                for i, child in enumerate(children)]
    return [(_checked_path(results), None, result)]


def _native_attempt(packet):
    # A blocked broker response keeps failed native replay evidence at the top
    # level; it has no typed result or successful provisional reference.
    replay = packet.get('scratch_reference_replay', {}) if isinstance(packet, dict) else {}
    if isinstance(replay, dict) and replay.get('reference_policy') == 'native_bound_batch_measured': return True
    provenance = packet.get('execution_provenance', {}) if isinstance(packet, dict) else {}
    return isinstance(provenance, dict) and any(isinstance(item, dict)
        and isinstance(item.get('scratch_reference_replay'), dict)
        and item['scratch_reference_replay'].get('native_reference_provisional') is True
        for item in provenance.values())


def _native_provenance(results, result, candidate_sha):
    """Verify recorded artifact consistency, never recompute authorization.

    Certified copies may differ from raw receipts only by the formal evaluator's
    three documented transformations. No certificate, native engine or comparator
    is invoked, and raw failed/provisional families stay explicitly incomplete.
    """
    groups = []; pins = {}
    certified_names = ('reference-certified-receipt.json', 'reference_after-certified-receipt.json')
    document_name = 'native-reference-certification.json'
    raw_names = ('reference-receipt.json', 'reference_after-receipt.json', 'candidate-receipt.json')
    names = (*raw_names, *certified_names, document_name)
    known_views = {view['id'] for view in (result.get('field_metrics') or {}).get('views', [])}
    for directory, view_id, record in _receipt_locations(results, result):
        paths = {name: _checked_path(directory / name) for name in names}
        raw_packets = {name: _read(paths[name]) for name in raw_names if paths[name].is_file()}
        extras_present = any(paths[name].exists() for name in (*certified_names, document_name))
        if not extras_present and not any(_native_attempt(packet) for packet in raw_packets.values()): continue
        reference_sha = result.get('reference_sha256')
        if (not isinstance(reference_sha, str) or len(reference_sha) != 64
                or any(character not in '0123456789abcdef' for character in reference_sha)):
            raise ValueError('Native diagnostic provenance requires the formal result reference fingerprint')
        artifacts = {}; packets = dict(raw_packets)
        for name, path in paths.items():
            if not path.exists(): artifacts[name] = None; continue
            if name not in packets: packets[name] = _read(path)
            fingerprint = _sha(path)
            artifacts[name] = {'file': str(path), 'sha256': fingerprint}; pins[str(path)] = fingerprint
        context = result.get('context'); candidate = packets.get('candidate-receipt.json')
        for role in ('reference', 'reference_after', 'candidate'):
            raw = packets.get(role + '-receipt.json')
            if raw is None: continue
            if not isinstance(raw, dict) or raw.get('artifact_role') != role:
                raise ValueError('Native diagnostic raw receipt role mismatch')
            if context is not None and raw.get('context') != context:
                raise ValueError('Native diagnostic raw execution context mismatch')
        certificate = packets.get(document_name)
        def check_binding(value):
            if (not isinstance(value, dict)
                    or value.get('policy') != 'observed_native_reference_input_and_output_bracket_v1'
                    or value.get('candidate_cpt_sha256') != candidate_sha
                    or result.get('reference_sha256') is not None
                        and value.get('reference_cpt_sha256') != result['reference_sha256']
                    or value.get('view_id') not in known_views
                    or view_id is not None and value.get('view_id') != view_id):
                raise ValueError('Native diagnostic certificate artifact binding mismatch')
            if not isinstance(context, dict) or value.get('context_sha256') != _canonical_sha(context):
                raise ValueError('Native diagnostic certificate execution context mismatch')
            if candidate is not None and value.get('candidate_receipt_sha256') != _canonical_sha(candidate):
                raise ValueError('Native diagnostic certificate candidate receipt mismatch')
            if any(value.get(flag) is not False for flag in ('multi_table_atomicity_verified',
                    'historical_finereport_session_equivalence_verified', 'business_correctness_verified')):
                raise ValueError('Native diagnostic certificate limitation mismatch')
        if certificate is not None: check_binding(certificate)
        family_certificate = certificate; copy_checks = {}
        for role, name in zip(('reference', 'reference_after'), certified_names):
            copied = packets.get(name); raw = packets.get(role + '-receipt.json')
            copy_checks[role] = False
            if copied is None: continue
            if (not isinstance(copied, dict) or result.get('reference_sha256') is not None
                    and copied.get('cpt_sha256') != result['reference_sha256']):
                raise ValueError('Certified diagnostic reference fingerprint mismatch')
            embedded = copied.get('native_comparison_certification'); check_binding(embedded)
            if (copied.get('artifact_role') != role or copied.get('context') != context
                    or copied.get('comparison_authorized') is not True
                    or not isinstance(copied.get('views'), dict) or set(copied['views']) != {embedded['view_id']}):
                raise ValueError('Certified diagnostic receipt role/context/view mismatch')
            if family_certificate is None: family_certificate = embedded
            elif embedded != family_certificate: raise ValueError('Native diagnostic certificate copy mismatch')
            if raw is None: continue
            if raw.get('comparison_authorized') is not False or copied.get('comparison_authorized') is not True:
                raise ValueError('Native diagnostic recorded authorization transformation mismatch')
            # Compare remainders, without assigning an authorization flag or
            # altering any values, context, role, view, identity or proof field.
            original_body = deepcopy(raw); original_body.pop('comparison_authorized')
            original_body.pop('comparison_unavailable_reason', None)
            copied_body = deepcopy(copied); copied_body.pop('comparison_authorized')
            copied_body.pop('native_comparison_certification')
            if copied_body != original_body: raise ValueError('Native diagnostic certified copy differs from raw receipt')
            copy_checks[role] = True
        if family_certificate is not None:
            key = family_certificate['view_id']
            for packet in raw_packets.values():
                if not isinstance(packet.get('views'), dict) or set(packet['views']) != {key}:
                    raise ValueError('Native diagnostic raw logical view mismatch')
        groups.append({'view_id': view_id if view_id is not None else ((family_certificate or {}).get('view_id')
                or (next(iter(known_views)) if len(known_views) == 1 else None)),
            'artifacts': artifacts, 'artifact_set_complete': all(value is not None for value in artifacts.values()),
            'certified_copy_consistency': copy_checks, 'candidate_receipt_binding_checked': candidate is not None and family_certificate is not None,
            'certification_recomputed': False, 'reported_certificate_limitations': {
                flag: certificate.get(flag) for flag in ('multi_table_atomicity_verified',
                    'historical_finereport_session_equivalence_verified', 'business_correctness_verified')
            } if certificate is not None else {},
            'scope': 'Recorded artifact consistency only; no new comparison authorization or business approval.'})
    return groups, pins


def _execution_packets(results, result, candidate_sha):
    packets = {role: {} for role in ('reference', 'candidate', 'reference_after')}; pins = {}
    for directory, view_id, record in _receipt_locations(results, result):
        declared_hashes = record.get('receipt_sha256', {})
        if not isinstance(declared_hashes, dict): raise ValueError('Recorded receipt hashes must be a mapping')
        for role in packets:
            path = _checked_path(directory / (role + '-receipt.json'))
            if not path.is_file(): continue
            packet = _read(path); fingerprint = _sha(path)
            if role in declared_hashes and declared_hashes[role] != fingerprint:
                raise ValueError('Execution receipt differs from formal result fingerprint')
            expected = candidate_sha if role == 'candidate' else result.get('reference_sha256')
            if expected is not None and packet.get('cpt_sha256') != expected:
                raise ValueError('Execution receipt fingerprint mismatch')
            pins[str(path)] = fingerprint
            for key, table in packet.get('views', {}).items():
                if view_id is not None and key != view_id: raise ValueError('Execution receipt logical view mismatch')
                if key in packets[role]: raise ValueError('Duplicate execution diagnostic view')
                packets[role][key] = table
    return packets, pins


def _observed_count(table):
    weights = table.get('row_multiplicities')
    if weights is not None:
        if not isinstance(weights, list) or any(type(w) is not int or w <= 0 for w in weights):
            raise ValueError('Invalid observed row multiplicities')
        return sum(weights)
    rows = table.get('rows')
    return len(rows) if isinstance(rows, list) else None


def export_field_diagnostics(job_path, output):
    """Export strict, partial-overlap and binding diagnostics without execution.

    Job fields: results (completed result directory), exact candidate CPT/hash,
    optional source_scope pointer and explicit id/source_dataset mappings.
    A source binding absence never changes or filters benchmark expectations.
    """
    job_path = _resolve(job_path); job = _read(job_path)
    required = {'results', 'candidate_cpt', 'candidate_sha256'}
    if not isinstance(job, dict) or not required <= job.keys() or set(job) - required - {'source_scope', 'views'}:
        raise ValueError('Invalid diagnostic job fields')
    resolve = lambda key: _resolve(job[key], job_path.parent)
    candidate = resolve('candidate_cpt'); results = resolve('results'); output = _resolve(output)
    if output.exists(): raise ValueError('Diagnostic output must be new')
    if _sha(candidate) != job['candidate_sha256']: raise ValueError('Candidate CPT fingerprint mismatch')
    result_path = results / 'result.json'; result = _read(result_path)
    if result.get('candidate_sha256') != job['candidate_sha256']:
        raise ValueError('Result candidate fingerprint mismatch')
    scope = _source_registration(job['source_scope']) if job.get('source_scope') else None
    mapping = _mapping(job.get('views'), scope)
    packets, pins = _execution_packets(results, result, job['candidate_sha256'])
    metrics = result.get('field_metrics') or {}; views = metrics.get('views', [])
    if not isinstance(views, list): raise ValueError('Field metrics views required')
    native_provenance, native_pins = _native_provenance(results, result, job['candidate_sha256'])
    pins.update(native_pins)
    fields = []; view_rows = []; matches = 0; cells = 0; measurable = 0; present = 0; presence_measured = 0
    seen = set()
    for view in views:
        key = view['id']
        if key in seen: raise ValueError('Duplicate metric view')
        seen.add(key); table = packets['candidate'].get(key)
        reference_table = packets['reference'].get(key); after_table = packets['reference_after'].get(key)
        columns = table.get('columns', []) if table else []
        candidate_types = {column['name']: column.get('type') for column in columns}
        if len(candidate_types) != len(columns): raise ValueError('Duplicate candidate field names')
        rowcounts = {'reference_rows': view.get('reference_rows', _observed_count(reference_table) if reference_table else None),
                     'candidate_rows': view.get('candidate_rows', _observed_count(table) if table else None),
                     'reference_after_rows': _observed_count(after_table) if after_table else None}
        view_rows.append({'id': key, **rowcounts, 'comparison_scope': view.get('comparison_scope'),
            'reason': view.get('reason'), 'extra_candidate_fields': deepcopy(view.get('extra_fields',
                sorted(set(candidate_types) - {f['name'] for f in view.get('fields', [])}))),
            'complete_relation_proofs': {role: deepcopy(packets[role].get(key, {}).get('complete_relation')) for role in packets},
            'reference_auxiliary_scope_excluded': False})
        names = set()
        for raw_field in view.get('fields', []):
            name = raw_field['name']
            if name in names: raise ValueError('Duplicate reference diagnostic field')
            names.add(name)
            matched = raw_field.get('matched_cells'); expected = raw_field.get('expected_cells')
            value_accuracy = raw_field.get('value_accuracy')
            for count in (matched, expected):
                if count is not None and (type(count) is not int or count < 0): raise ValueError('Invalid secondary cell count')
            if matched is not None and expected is not None:
                if matched > expected: raise ValueError('Secondary matched cells exceed denominator')
                derived = 100 * matched / expected if expected else None
                if value_accuracy != derived: raise ValueError('Secondary value accuracy inconsistent with recorded cells')
                if raw_field.get('state') != 'not_comparable':
                    matches += matched; cells += expected; measurable += 1
            if value_accuracy is not None and (type(value_accuracy) not in (int, float) or not math.isfinite(value_accuracy) or not 0 <= value_accuracy <= 100):
                raise ValueError('Invalid secondary value accuracy')
            presence = name in candidate_types if table is not None else (False if raw_field.get('state') == 'missing'
                else raw_field.get('candidate_type') is not None if 'candidate_type' in raw_field else None)
            if presence is not None: presence_measured += 1; present += presence
            reason = raw_field.get('reason') or view.get('reason') or ('exact_typed_field_equal' if raw_field.get('state') == 'correct'
                else 'missing_candidate_output_field' if raw_field.get('state') == 'missing'
                else 'exact_typed_field_unequal' if raw_field.get('state') == 'incorrect' else 'measurement_unavailable')
            fields.append({**deepcopy(raw_field), 'view_id': key, 'diagnostic_reason': reason,
                'matched_cells': matched, 'expected_cells': expected, 'value_accuracy': value_accuracy,
                'candidate_field_present': presence, 'observed_candidate_type': candidate_types.get(name, raw_field.get('candidate_type')),
                **rowcounts, 'comparison_scope': view.get('comparison_scope'),
                'record_association_verified': view.get('comparison_scope') == 'unique_business_key',
                'denominator_basis': view.get('denominator_basis'),
                **{flag: view.get(flag) for flag in ('values_available', 'execution_verified', 'comparison_authorized')},
                **_alignment(scope, mapping.get(key), name)})
    report = {'policy': 'strict-primary-secondary-diagnostics-v1', 'case_id': result.get('case_id'),
        'primary_metric': result.get('primary_metric'), 'primary_score': result.get('primary_score'),
        'strict_result_score': result.get('score'), 'field_accuracy': result.get('field_accuracy'),
        'field_score': deepcopy(result.get('field_score')), 'score_scope_modified': False,
        'source_scope_temporal_order_verified': False,
        'source_scope_order_notice': 'Inventory is source-derived. Actual preregistration order requires the frozen pre-evaluation job/control pointer.',
        'source_scope': deepcopy(job.get('source_scope')), 'source_scope_limitations': scope.get('limitations') if scope else None,
        'secondary': {'observed_value_overlap_accuracy': 100 * matches / cells if cells else None,
            'matched_cells': matches, 'expected_cells': cells, 'fields_with_cell_measurements': measurable,
            'candidate_field_presence_accuracy': 100 * present / presence_measured if presence_measured else None,
            'fields_with_presence_measurements': presence_measured, 'candidate_fields_present': present,
            'scope': 'Only observed fields/cells; never a full-case score or evidence of unkeyed record association.'},
        'fields': fields, 'views': view_rows, 'evaluator_only': True,
        'verification_scope': 'Explanation of pinned evaluator receipts; no query execution or primary metric recomputation.',
        'primary_metric_recomputed': False, 'native_reference_provenance': native_provenance,
        'database_accessed': False, 'model_called': False, 'human_approved': False,
        'input_hashes': {str(job_path): _sha(job_path), str(result_path): _sha(result_path),
            str(candidate): _sha(candidate), **pins},
        'code_sha256': _sha(Path(__file__).resolve()),
        'field_difference_artifacts': [{'file': str(path), 'sha256': _sha(path)}
            for path in sorted(results.rglob('field-differences.json'))]}
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    _write(output / 'diagnostics.json', report)
    keys = list(dict.fromkeys(key for field in fields for key in field))
    with (output / 'fields.csv').open('x', encoding='utf-8-sig', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=keys); writer.writeheader(); writer.writerows(fields)
    return report
