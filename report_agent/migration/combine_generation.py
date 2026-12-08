"""Compose pinned formal generation batches without a model or database call.

This is a Manager artifact composition, not a new generation or business review.
Frozen source runs are read under their normal generation locks and never changed.
"""
from contextlib import ExitStack
from copy import deepcopy
import hashlib
import json
from pathlib import Path, PurePosixPath
import re

from report_agent.evidence.index import NormalizedEvidenceIndex
from report_agent.ingestion.cpt_dependencies import audit_cpt_dependencies
from report_agent.migration.cpt_case import load_private_cpt_case
from report_agent.reporting.finereport_parameters import compile_finereport_query
from report_agent.reporting.partial_delivery import (
    _pending_columns, complete_pending_interface, deliver_partial_report,
)
from report_agent.reporting.scoped_queries import execution_query_scopes
from report_agent.requirements.workflow import _lock


_IMPLEMENTATION_EXCEPTIONS = {
    'report_agent/migration/generation_job.py',
    'report_agent/migration/combine_generation.py',
}


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key: '+key)
        result[key] = value
    return result


def _decode(raw):
    def invalid_constant(value):
        raise ValueError('Non-finite JSON number: '+value)
    return json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_object,
        parse_constant=invalid_constant)


def _digest(value):
    # Identical to generation_job's frozen controls serialization, including
    # its default JSON separators. Do not use the compact index serialization.
    return _sha(json.dumps(value, ensure_ascii=False, sort_keys=True).encode())


def _write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+'\n', encoding='utf8')


def _fields(value, expected, label):
    if not isinstance(value, dict) or set(value) != expected:
        raise ValueError('Invalid '+label+' fields')


def _pin(value, label):
    if not isinstance(value, str) or not re.fullmatch('[a-f0-9]{64}', value):
        raise ValueError('Invalid '+label+' sha256')


def _path(base, value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('Nonempty file path required')
    return (base/value).resolve()


def _implementation(value):
    if not isinstance(value, dict) or not value:
        raise ValueError('Missing frozen implementation')
    result = {}
    for key, sha256 in value.items():
        normalized = key.replace('\\', '/')
        if (str(PurePosixPath(normalized)) != normalized or normalized.startswith('/')
                or '..' in PurePosixPath(normalized).parts
                or normalized.split('/')[0] not in {'report_agent', 'core'} or normalized in result):
            raise ValueError('Invalid or duplicate implementation path')
        _pin(sha256, 'implementation')
        result[normalized] = sha256
    return result


def _current_implementation():
    root = Path(__file__).resolve().parents[2]
    return {p.relative_to(root).as_posix(): _sha(p.read_bytes())
        for package in ('report_agent', 'core') for p in sorted((root/package).rglob('*'))
        if p.is_file() and '__pycache__' not in p.parts and p.suffix in {'.py', '.md', '.json', '.yaml', '.yml'}}


class _Snapshots:
    def __init__(self):
        self.files = {}

    def read(self, path, pin=None):
        path = path.resolve()
        raw = path.read_bytes()
        observed = _sha(raw)
        if pin is not None and observed != pin:
            raise ValueError('File fingerprint mismatch: '+str(path))
        if path in self.files and self.files[path] != observed:
            raise ValueError('Input snapshot changed: '+str(path))
        self.files[path] = observed
        return raw

    def json(self, path, pin=None):
        return _decode(self.read(path, pin))

    def verify(self):
        for path, sha256 in self.files.items():
            if _sha(path.read_bytes()) != sha256:
                raise ValueError('Input snapshot changed during composition: '+str(path))


def _load_batch(spec, run, manifest, snapshots):
    checkpoint = snapshots.json(run/'checkpoint.json', spec['checkpoint_sha256'])
    result = snapshots.json(run/'result.json', spec['result_sha256'])
    if (not isinstance(checkpoint, dict) or checkpoint.get('version') != 1
            or not isinstance(checkpoint.get('controls'), dict) or not isinstance(checkpoint.get('items'), dict)):
        raise ValueError('Invalid generation checkpoint')
    controls = checkpoint['controls']
    if checkpoint.get('input_hash') != _digest(controls):
        raise ValueError('Checkpoint input_hash differs from frozen controls')
    job = controls.get('job')
    if not isinstance(job, dict) or snapshots.json(run/'inputs/job.json') != job:
        raise ValueError('Frozen job snapshot differs from controls')
    if (controls.get('source_sha256') != manifest['source_sha256']
            or job.get('source_sha256') != manifest['source_sha256']
            or job.get('report_id') != manifest['report_id']):
        raise ValueError('Batch source/report identity differs')
    snapshots.read(run/'inputs/source.cpt', manifest['source_sha256'])
    index = NormalizedEvidenceIndex.from_dict(snapshots.json(run/'inputs/evidence-index.json'))
    if index.index_hash != controls.get('index_hash'):
        raise ValueError('Frozen evidence index differs from controls')
    if snapshots.json(run/'inputs/human-guides.json') != controls.get('human_guides'):
        raise ValueError('Frozen human guides differ from controls')
    contracts = controls.get('source_output_contracts')
    if not isinstance(contracts, dict):
        raise ValueError('Invalid source_output_contracts')
    if contracts and snapshots.json(run/'inputs/source-output-contracts.json') != contracts:
        raise ValueError('Frozen source output contracts differ from controls')
    semantic = controls.get('semantic_knowledge')
    if semantic is not None:
        saved = snapshots.json(run/'inputs/semantic-knowledge.json')
        saved.pop('receipt', None)  # post-freeze use receipt is explicitly mutable accounting
        if saved != semantic:
            raise ValueError('Frozen semantic snapshot differs from controls')
    if (not isinstance(result, dict) or result.get('report_delivered') is not True
            or result.get('input_hash') != checkpoint['input_hash']
            or result.get('report_id') != manifest['report_id']
            or result.get('source_sha256') != manifest['source_sha256']
            or result.get('index_hash') != index.index_hash):
        raise ValueError('Batch result is not a matching delivered generation')
    delivery = _path(run, result.get('delivery_file'))
    if not delivery.is_relative_to(run):
        raise ValueError('Batch delivery must be inside its run directory')
    _pin(result.get('delivery_sha256'), 'delivery')
    snapshots.read(delivery, result['delivery_sha256'])
    # Evidence revisions introducing additional refs need a separate explicit
    # provenance protocol. This narrow composer never authorizes from a union.
    return {'run':run, 'checkpoint':checkpoint, 'controls':controls, 'result':result, 'index':index,
        'delivery':delivery, 'implementation':_implementation(controls.get('implementation'))}


def _common_controls(controls):
    value = deepcopy(controls)
    value.pop('implementation', None)
    value.pop('preflight_technical_tasks', None)
    value['job'].pop('output', None)
    value['job'].pop('generation_dataset_ids', None)
    static = value.get('static_module_evidence')
    if not isinstance(static, dict) or not isinstance(static.get('summary'), dict):
        raise ValueError('Missing frozen static module controls')
    static['summary'].pop('datasets', None)
    return value


def _validate_implementations(batches, current):
    differences = []
    baseline = batches[0]['implementation']
    for label, implementation in [(f'batch-{i}', batch['implementation']) for i, batch in enumerate(batches)] + [('composition', current)]:
        for path in sorted(set(baseline) | set(implementation)):
            before, after = baseline.get(path), implementation.get(path)
            if before == after:
                continue
            if path not in _IMPLEMENTATION_EXCEPTIONS:
                raise ValueError('Frozen implementation differs for '+path+' in '+label)
            differences.append({'scope':label, 'file':path, 'baseline_sha256':before, 'sha256':after,
                'reason':'explicit composition compatibility exception; not an identical implementation'})
    return differences


def _selected_items(batches, assignments, datasets, audit):
    originals, safe_items, diagnostics, technical_tasks = {}, {}, [], []
    overlapping_summaries = {}
    for number, batch in enumerate(batches):
        summary = batch['controls']['static_module_evidence']['summary']
        summaries = summary.get('datasets')
        if not isinstance(summaries, dict):
            raise ValueError('Invalid static module dataset summary')
        for dataset_id, row in summaries.items():
            if dataset_id in overlapping_summaries and row != overlapping_summaries[dataset_id]:
                raise ValueError('Overlapping static module dataset summary differs: '+dataset_id)
            overlapping_summaries[dataset_id] = row
        for task in batch['result'].get('technical_tasks', []):
            dataset_id = task.get('dataset_id')
            if task.get('kind') == 'generation_dataset_not_requested':
                continue
            if dataset_id is not None and assignments.get(dataset_id) != number:
                continue
            if task not in technical_tasks:
                technical_tasks.append(deepcopy(task))
    for dataset in datasets:
        dataset_id = dataset.dataset_id
        number = assignments[dataset_id]
        batch = batches[number]
        row = batch['checkpoint']['items'].get(dataset_id)
        if (not isinstance(row, dict) or row.get('state') == 'not_requested'
                or row.get('name') != dataset.name):
            raise ValueError('Dataset assignment has no matching requested row: '+dataset_id)
        requested = batch['controls']['job'].get('generation_dataset_ids')
        if requested is not None and dataset_id not in requested:
            raise ValueError('Dataset assignment lies outside requested generation scope: '+dataset_id)
        summary = batch['controls']['static_module_evidence']['summary']
        if summary.get('configured') and dataset_id not in summary['datasets']:
            raise ValueError('Dataset assignment lacks frozen static module summary: '+dataset_id)
        originals[dataset_id] = deepcopy(row)
        safe = deepcopy(row)
        # Only independently checked refs can reach the adapter's shared list.
        # Failed/no-SQL rows may contain malformed metadata in old snapshots.
        safe['schema_refs'] = []
        job = batch['controls']['job']
        sql = row.get('safe_rejected_sql') or row.get('sql')
        if sql:
            try:
                refs = row.get('schema_refs')
                known = {record.ref_id for record in batch['index'].records if record.ref_id.startswith('schema:u9:')}
                if (not isinstance(refs, list) or any(not isinstance(ref, str) or ref not in known for ref in refs)
                        or len(refs) != len(set(refs))):
                    raise ValueError('Row schema_refs must belong to its own frozen evidence index')
                bindings = row.get('physical_namespace_bindings')
                if bindings != batch['index'].config.get('physical_namespace_bindings'):
                    raise ValueError('Row namespace bindings differ from its frozen evidence index')
                options = {'parameter_types':job.get('parameter_types'),
                    'query_scope_mode':job.get('query_scope_mode', 'bounded_query_v1'), 'namespace_bindings':bindings}
                compile_finereport_query(sql, refs, job['max_rows'], **options)
                if row.get('safe_rejected_sql'):
                    completed, _, _ = complete_pending_interface(sql,
                        _pending_columns(dataset, audit, batch['controls']['source_output_contracts'].get(dataset.name, {})),
                        job['max_rows'], query_scope_mode=options['query_scope_mode'])
                    compile_finereport_query(completed, refs, job['max_rows'], **options)
                safe['schema_refs'] = list(refs)
            except Exception as error:
                # Crucially remove both SQL variants before the existing delivery
                # adapter sees its shared refs. A union can never rescue this row.
                safe.pop('sql', None); safe.pop('safe_rejected_sql', None)
                safe.update(state='failed', error_type='CompositionSQLValidationRejected')
                diagnostic = {'kind':'composition_sql_rejected', 'dataset_id':dataset_id, 'batch_index':number,
                    'error_type':type(error).__name__, 'message':str(error),
                    'owner':'framework_manager', 'requires_company_answer':False, 'business_approved':False}
                diagnostics.append(diagnostic); technical_tasks.append(diagnostic)
        safe_items[dataset_id] = safe
    return originals, safe_items, diagnostics, technical_tasks


def combine_generation_batches(manifest_path):
    """Validate immutable formal runs and write a new, unapproved full CPT."""
    snapshots = _Snapshots()
    manifest_path = Path(manifest_path).resolve()
    raw_manifest = snapshots.read(manifest_path)
    manifest = _decode(raw_manifest)
    _fields(manifest, {'version', 'source_cpt', 'source_sha256', 'report_id', 'output', 'batches', 'dataset_assignments'}, 'composition manifest')
    if type(manifest['version']) is not int or manifest['version'] != 1:
        raise ValueError('Unsupported composition manifest version')
    _pin(manifest['source_sha256'], 'source')
    source = _path(manifest_path.parent, manifest['source_cpt'])
    output = _path(manifest_path.parent, manifest['output'])
    specs = manifest['batches']
    if not isinstance(specs, list) or not specs:
        raise ValueError('Nonempty batch list required')
    runs = []
    for spec in specs:
        _fields(spec, {'run_directory', 'checkpoint_sha256', 'result_sha256'}, 'batch')
        _pin(spec['checkpoint_sha256'], 'checkpoint'); _pin(spec['result_sha256'], 'result')
        runs.append(_path(manifest_path.parent, spec['run_directory']))
    if len(runs) != len(set(runs)):
        raise ValueError('Duplicate batch run directory')
    if output.exists():
        raise ValueError('Composition output exists; choose a new directory')
    if (output in source.parents or output == source or output in manifest_path.parents
            or any(output == run or output.is_relative_to(run) or run.is_relative_to(output) for run in runs)):
        raise ValueError('Composition output must be separate from source and batch snapshots')
    with ExitStack() as resources:
        # Same nonblocking ownership protocol as generate_report --live/resume.
        for run in sorted(runs):
            resources.enter_context(_lock(run.parent/('.'+run.name+'.generation.lock')))
        raw = snapshots.read(source, manifest['source_sha256'])
        case = load_private_cpt_case(source, report_id=manifest['report_id'])
        audit = audit_cpt_dependencies(source)
        if case.source_sha256 != manifest['source_sha256'] or audit['source_sha256'] != manifest['source_sha256']:
            raise ValueError('Source changed during composition')
        if audit['duplicate_definition_names']:
            raise ValueError('Ambiguous source dataset definitions')
        scopes = execution_query_scopes(raw)
        top_ids = {row['source_dataset_id'] for row in scopes if row['top_level']}
        datasets = [row for row in case.datasets if row.kind == 'sql' and row.dataset_id in top_ids]
        assignments = manifest['dataset_assignments']
        if (not isinstance(assignments, dict) or set(assignments) != top_ids
                or {d.dataset_id for d in datasets} != top_ids or not top_ids
                or any(type(index) is not int or not 0 <= index < len(runs) for index in assignments.values())):
            raise ValueError('Dataset assignment coverage must exactly match source top-level SQL datasets')
        batches = [_load_batch(spec, run, manifest, snapshots) for spec, run in zip(specs, runs)]
        common = _common_controls(batches[0]['controls'])
        for batch in batches[1:]:
            if _common_controls(batch['controls']) != common:
                raise ValueError('Batch frozen controls differ beyond output and generation subset')
        current = _current_implementation()
        implementation_differences = _validate_implementations(batches, current)
        originals, safe_items, diagnostics, tasks = _selected_items(batches, assignments, datasets, audit)
        snapshots.verify()
        # Lock output after all validations; no output directory is created on
        # rejection, including source, controls, assignment or implementation.
        output.parent.mkdir(parents=True, exist_ok=True)
        resources.enter_context(_lock(output.parent/('.'+output.name+'.generation.lock')))
        if output.exists():
            raise ValueError('Composition output exists; choose a new directory')
        output.mkdir(mode=0o700)
        inputs = output/'inputs'; inputs.mkdir()
        (inputs/'composition-manifest.json').write_bytes(raw_manifest)
        (inputs/'source.cpt').write_bytes(raw)
        frozen_batches = []
        for number, batch in enumerate(batches):
            target = inputs/f'batch-{number:03d}'; target.mkdir()
            for name in ('checkpoint.json', 'result.json'):
                (target/name).write_bytes(snapshots.read(batch['run']/name))
            frozen_batches.append({'batch_index':number, 'run_directory':str(batch['run']),
                **{key:specs[number][key] for key in ('checkpoint_sha256', 'result_sha256')},
                'input_hash':batch['checkpoint']['input_hash'], 'index_hash':batch['index'].index_hash,
                'delivery_file':str(batch['delivery']), 'delivery_sha256':batch['result']['delivery_sha256']})
        _write(output/'dataset-assignments.json', assignments)
        _write(output/'selected-items.json', originals)
        job = batches[0]['controls']['job']
        refs = sorted({ref for row in safe_items.values() for ref in row.get('schema_refs', [])})
        delivery = deliver_partial_report(raw, datasets, audit, safe_items,
            batches[0]['controls']['source_output_contracts'], {**job, 'delivery_technical_tasks':tasks}, output, refs)
        result = {**delivery, 'state':'manager_composition', 'operation':'Manager composition of frozen generated rows',
            'report_id':manifest['report_id'], 'source_sha256':manifest['source_sha256'],
            'manifest_sha256':_sha(raw_manifest), 'dataset_assignments':assignments, 'batches':frozen_batches,
            'composition_diagnostics':diagnostics, 'implementation_differences':implementation_differences,
            'identical_implementation':not implementation_differences, 'composition_implementation':current,
            'input_file_fingerprints':{str(path):sha256 for path, sha256 in snapshots.files.items()},
            'model_calls':0, 'model_attempted':False, 'codex_invoked':False,
            'generation_tokens':0, 'preparation_tokens':0, 'database_accessed':False, 'sql_executed':False,
            'candidate_generated':False, 'business_approved':False, 'human_approved':False,
            'independent_review_passed':False, 'finereport_render_verified':False,
            'source_artifacts_unchanged':True, 'notice':'Manager composition only; original generation and pending states retained. No new model, SQL execution or business approval.'}
        snapshots.verify()
        _write(output/'composition-receipt.json', result)
        _write(output/'result.json', result)
        return result
