"""E4: archived synthetic feedback -> new revision -> bounded real planning.

Preparation never calls a model. The prior rule is preregistered, not extracted
from evaluator answers or chosen in response to a score. E2 artifacts stay read
only; fixture clients and actual live model runs are labelled separately.
"""
import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.execution import digest, execute_query, prepare_query
from core.experiments.semantic_cases import load_case, prepare_case_candidate
from core.experiments.exact_fixture import make_exact_fixture_fetcher
from core.experiments.semantic_suite import (
    _BudgetExceeded, _LoggedClient, _config, _payload_safe,
    _save_state, _validate, score_result,
)
from core.semantics import SemanticRepository
from report_agent.knowledge.integration import attach_confirmed_knowledge
from report_agent.presentation.html_report import render_report, validate_report_bundle
from report_agent.requirements.contracts import artifact_hash, load_requirement
from report_agent.requirements.generation import propose_query_contract
from report_agent.requirements.workflow import _client, _lock, _write


_TRIAL = 'time_basis--without'
_LABEL = 'SYSTEM_TEST_SYNTHETIC'


def _read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _copy(source, target, parent_files):
    source, target = Path(source).resolve(), Path(target)
    raw = source.read_bytes()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open('xb') as stream:
        stream.write(raw)
    target.chmod(0o600)
    parent_files[str(source)] = hashlib.sha256(raw).hexdigest()


def prepare_feedback_experiment(suite_job_path, output_dir):
    """Freeze one completed E2 baseline and a fresh, unapproved report revision."""
    output = Path(output_dir).resolve()
    if output.exists():
        raise FileExistsError('E4 preparation requires a fresh output directory')
    suite_job_path = Path(suite_job_path).resolve()
    job, parent = _config(suite_job_path)
    suite_manifest, suite_state = _validate(parent, job)
    saved = suite_state['trials'].get(_TRIAL, {})
    if not saved.get('result_sha256'):
        raise ValueError('A completed E2 time_basis--without baseline is required')
    trial = parent / 'trials' / _TRIAL
    baseline = _read(trial / 'result.json')
    if digest(baseline) != saved['result_sha256']:
        raise ValueError('Parent result fingerprint changed')
    parent_candidate = _read(trial / 'candidate.json')
    if artifact_hash(parent_candidate) != parent_candidate.get('sha256'):
        raise ValueError('Parent candidate fingerprint changed')
    inputs = _read(parent / 'generator/time_basis/input.json')
    context = inputs['knowledge_context']
    expected_parent = attach_confirmed_knowledge(_read(parent / 'generator/time_basis/candidate.json'),
        inputs['requirement'], inputs['registry'], SemanticRepository(trial / 'knowledge.sqlite', readonly=True).store,
        context['on_date'], retrieval_context=context)
    if expected_parent['sha256'] != parent_candidate['sha256']:
        raise ValueError('Parent candidate differs from its frozen generator and without-knowledge binding')
    bundle = validate_report_bundle(trial / 'html')
    if bundle['bundle_sha256'] != baseline['bundle_sha256']:
        raise ValueError('Parent HTML bundle fingerprint changed')
    for name in ('proposal', 'snapshot'):
        if baseline.get(name + '_sha256') and _sha(trial / (name + '.json')) != baseline[name + '_sha256']:
            raise ValueError('Parent trial artifact fingerprint changed')
    if baseline.get('proposal_sha256'):
        original_proposal = _read(trial / 'proposal.json')
        if original_proposal['candidate_sha256'] != parent_candidate['sha256']:
            raise ValueError('Parent candidate was not bound to the recorded R0 proposal')
    source_feedback = inputs['prior_feedback']
    rule = inputs['knowledge_proposals'][0]['content']['rule']
    if source_feedback['origin'] != _LABEL or source_feedback['instruction'] != rule:
        raise ValueError('E4 feedback must be the unchanged preregistered prior-task rule')
    calls = [deepcopy(row) for row in suite_state['calls'] if row['trial_id'] == _TRIAL]
    if not calls or not all(row.get('prompt_sha256') for row in calls):
        raise ValueError('Parent original prompt evidence is required')

    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    parent_files = {}
    for source, relative in [(suite_job_path, 'original/suite-job.json'),
        (parent / 'manifest.json', 'original/suite-manifest.json'),
        (parent / 'generator/time_basis/input.json', 'original/input.json'),
        (parent / 'evaluator/time_basis.json', 'evaluator.json'),
        (parent / 'sources/time_basis.sqlite', 'original/source.sqlite'),
        (trial / 'candidate.json', 'original/candidate.json'),
        (trial / 'result.json', 'original/result.json')]:
        _copy(source, output / relative, parent_files)
    for folder in [trial / 'html']:
        for source in sorted(folder.rglob('*')):
            if source.is_file():
                _copy(source, output / 'original/html' / source.relative_to(folder), parent_files)
    for name in ('proposal.json', 'snapshot.json'):
        if (trial / name).is_file():
            _copy(trial / name, output / 'original' / name, parent_files)
    for row in calls:
        for source in sorted((parent / 'calls' / f"{row['number']:04d}").iterdir()):
            if source.is_file():
                _copy(source, output / 'original/calls' / f"{row['number']:04d}" / source.name, parent_files)
    _write(output / 'original/call-receipts.json', calls)
    feedback = dict(schema_version=1, id=_LABEL + ':feedback-revision:time_basis:r2',
        origin=_LABEL, instruction=rule, original_feedback_id=source_feedback['id'],
        source_refs=deepcopy(source_feedback['source_refs']),
        provenance='preregistered_prior_task_rule; independent of R0 score or reference rows',
        parent_candidate_sha256=parent_candidate['sha256'], parent_bundle_sha256=baseline['bundle_sha256'],
        business_approved=False)
    _payload_safe(feedback)
    feedback['sha256'] = artifact_hash(feedback)
    _write(output / 'feedback.json', feedback)

    requirement = deepcopy(inputs['requirement'])
    requirement.update(revision_id='r2', parent_revision_id=requirement['revision_id'],
        title=requirement['title'] + ' | feedback r2',
        guidance=[_LABEL + ' revision responds to archived feedback ' + feedback['id']])
    requirement = load_requirement(requirement)
    case = load_case('time_basis')
    case['generator_input'] = dict(inputs, requirement=requirement)
    candidate = prepare_case_candidate(case)
    repository = SemanticRepository(output / 'r2/knowledge.sqlite')
    proposal = deepcopy(inputs['knowledge_proposals'][0])
    proposal.update(entry_id=proposal['entry_id'] + ':feedback-r2',
        raw_feedback_refs=[source_feedback['id'], feedback['id']])
    proposed = repository.propose(proposal)
    approved = repository.approve(proposed['entry_id'], reviewer=_LABEL, role='it',
                                  proposal_sha256=proposed['sha256'])
    context = inputs['knowledge_context']
    candidate = attach_confirmed_knowledge(candidate, requirement, inputs['registry'], repository.store,
        context['on_date'], retrieval_context=context)
    if candidate['sha256'] == parent_candidate['sha256']:
        raise ValueError('Feedback revision must produce a new candidate fingerprint')
    _write(output / 'r2/requirement.json', requirement)
    _write(output / 'r2/candidate.json', candidate)
    _write(output / 'r2/task-approval.json', dict(approved_scopes=[], approval_inherited=False,
        business_approved=False, origin=_LABEL))
    frozen = {path.relative_to(output).as_posix():_sha(path)
              for path in sorted(output.rglob('*')) if path.is_file()}
    manifest = dict(schema_version=1, experiment_id='E4', synthetic_inputs=True,
        business_approved=False, enterprise_database_accessed=False, approval_inherited=False,
        suite_job=str(suite_job_path), suite_root=str(parent), parent_trial_id=_TRIAL,
        parent_binding_sha256=suite_manifest['binding_sha256'],
        parent_model_execution=suite_state.get('model_execution'),
        parent_candidate_sha256=parent_candidate['sha256'], candidate_sha256=candidate['sha256'],
        parent_bundle_sha256=baseline['bundle_sha256'], feedback_sha256=feedback['sha256'],
        knowledge_version={key:approved[key] for key in ('entry_id','version','sha256')},
        model=deepcopy(job['model']), max_rows=job['max_rows'], max_model_calls=2,
        parent_files=parent_files, frozen_files=frozen, implementation_sha256=_sha(__file__))
    manifest['binding_sha256'] = digest(manifest)
    _write(output / 'manifest.json', manifest)
    _save_state(output, dict(binding_sha256=manifest['binding_sha256'], phase='prepared', calls=[]))
    _check_parent(manifest)
    return manifest


def _check_parent(manifest):
    for path, expected in manifest['parent_files'].items():
        if _sha(path) != expected:
            raise ValueError('Frozen parent artifact fingerprint changed')


def _validate_feedback(output):
    manifest = _read(output / 'manifest.json')
    if digest({key:value for key, value in manifest.items() if key != 'binding_sha256'}) != manifest['binding_sha256']:
        raise ValueError('Frozen E4 manifest fingerprint changed')
    if manifest['implementation_sha256'] != _sha(__file__):
        raise ValueError('Frozen E4 implementation fingerprint changed')
    job, parent = _config(manifest['suite_job'])
    original, _ = _validate(parent, job)
    if original['binding_sha256'] != manifest['parent_binding_sha256']:
        raise ValueError('Frozen parent suite binding changed')
    _check_parent(manifest)
    for relative, expected in manifest['frozen_files'].items():
        if _sha(output / relative) != expected:
            raise ValueError('Frozen E4 input fingerprint changed')
    state = _read(output / 'state.json')
    if (digest({key:value for key, value in state.items() if key != 'state_sha256'}) != state.get('state_sha256')
            or state['binding_sha256'] != manifest['binding_sha256']):
        raise ValueError('E4 attempt state fingerprint changed')
    if len(state['calls']) > 2:
        raise ValueError('E4 call budget exceeded')
    for number, row in enumerate(state['calls'], 1):
        if row['number'] != number:
            raise ValueError('E4 model-call sequence changed')
        for name, key in [('input.json','input_sha256'), ('prompt.txt','prompt_sha256'), ('output.json','output_sha256')]:
            if row.get(key) and _sha(output / 'calls' / f'{number:04d}' / name) != row[key]:
                raise ValueError('E4 model artifact fingerprint changed')
    return manifest, state


def _usage(state):
    values = dict(total_calls=len(state['calls']), known_input_tokens=0, known_output_tokens=0, unknown_calls=0)
    for row in state['calls']:
        usage = row.get('usage')
        if isinstance(usage, dict) and all(type(usage.get(key)) is int and usage[key] >= 0
                                          for key in ('input_tokens','output_tokens')):
            values['known_input_tokens'] += usage['input_tokens']
            values['known_output_tokens'] += usage['output_tokens']
        if not row.get('usage_complete'):
            values['unknown_calls'] += 1
    values['total_tokens'] = (None if values['unknown_calls'] else
                             values['known_input_tokens'] + values['known_output_tokens'])
    return values


def _finish(output, manifest, state, status, pending, snapshot=None, error_type=None, elapsed=None, *, recovery=False):
    _check_parent(manifest)
    source = output / 'original/source.sqlite'
    unchanged = _sha(source) == manifest['frozen_files']['original/source.sqlite']
    if not unchanged:
        raise ValueError('Frozen E4 synthetic source fingerprint changed')
    requirement, candidate = _read(output / 'r2/requirement.json'), _read(output / 'r2/candidate.json')
    case = load_case('time_basis')
    case['evaluator_only'] = _read(output / 'evaluator.json')
    after = score_result(case, snapshot=snapshot, pending=pending, state=status)
    baseline = _read(output / 'original/result.json')
    before = baseline['score']
    spec = dict(title=requirement['title'], scope=requirement['scope'],
        columns=[dict(name=field['id'],label=field['label']) for field in requirement['fields']])
    visible = None if snapshot is None else {key:snapshot[key] for key in
        ('columns','rows','complete','query_sha256','parameters_sha256','executed_at','source_id')}
    preserved = {}
    if recovery:
        mutable = {output / 'state.json', output / 'state.tmp', output / 'feedback.lock'}
        preserved = {path.relative_to(output).as_posix():_sha(path)
                     for path in sorted(output.rglob('*')) if path.is_file() and path not in mutable}
        directory = output / 'recoveries' / uuid.uuid4().hex
        directory.mkdir(parents=True, exist_ok=False, mode=0o700)
        html = directory / 'html'
        result_path = directory / 'result.json'
    else:
        html, result_path = output / 'r2/html', output / 'result.json'
        if html.exists() or result_path.exists():
            raise ValueError('Unclaimed E4 artifacts require separate recovery; no artifact was overwritten')
    bundle = render_report(spec, visible, html, pending=pending)
    a, b = before['primary_value_accuracy'], after['primary_value_accuracy']
    result = dict(schema_version=1, experiment_id='E4', synthetic_inputs=True, model_execution=state['model_execution'],
        state=status, pending=pending, error_type=error_type, elapsed_seconds=elapsed,
        business_approved=False, enterprise_database_accessed=False, approval_inherited=False,
        parent_candidate_sha256=manifest['parent_candidate_sha256'], candidate_sha256=candidate['sha256'],
        parent_state=baseline['state'], parent_model_execution=manifest['parent_model_execution'],
        preserved_artifacts=preserved,
        parent_bundle_sha256=manifest['parent_bundle_sha256'], bundle_sha256=bundle['bundle_sha256'],
        feedback_sha256=manifest['feedback_sha256'], knowledge_use_receipt=candidate.get('knowledge_use_receipt'),
        knowledge_versions=[{key:entry[key] for key in ('entry_id','version','sha256')}
                            for entry in candidate.get('knowledge_entries',[])],
        score_before=before, score_after=after, primary_value_accuracy_delta=b-a if a is not None and b is not None else None,
        source_unchanged=unchanged, parent_artifacts_unchanged=True,
        html=str(html / 'index.html'), usage=_usage(state), model={key:manifest['model'][key]
             for key in ('name','reasoning_effort')}, max_model_calls=2,
        proposal_sha256=_sha(output / 'r2/proposal.json') if (output / 'r2/proposal.json').exists() else None,
        snapshot_sha256=_sha(output / 'r2/snapshot.json') if (output / 'r2/snapshot.json').exists() else None)
    _write(result_path, result)
    state.update(phase='completed', result_file=result_path.relative_to(output).as_posix(), result_sha256=digest(result))
    _save_state(output, state)
    return result


def _completed(output, state):
    result = _read(output / state['result_file'])
    if digest(result) != state['result_sha256']:
        raise ValueError('Completed E4 result fingerprint changed')
    for relative, expected in result.get('preserved_artifacts', {}).items():
        if _sha(output / relative) != expected:
            raise ValueError('Preserved E4 artifact fingerprint changed')
    for name in ('proposal','snapshot'):
        if result.get(name + '_sha256') and _sha(output / 'r2' / (name + '.json')) != result[name + '_sha256']:
            raise ValueError('Completed E4 artifact fingerprint changed')
    if validate_report_bundle(Path(result['html']).parent)['bundle_sha256'] != result['bundle_sha256']:
        raise ValueError('Completed E4 HTML bundle fingerprint changed')
    return result


def run_feedback_experiment(output_dir, *, live=False, client=None):
    """Run once with the configured real client, or an explicitly labelled test seam."""
    output = Path(output_dir).resolve()
    with _lock(output / 'feedback.lock'):
        manifest, state = _validate_feedback(output)
        mode = 'fixture' if client is not None else 'live' if live else None
        if mode and state.get('model_execution', mode) != mode:
            raise ValueError('Cannot mix fixture and live E4 attempts')
        if state.get('result_sha256'):
            return _completed(output, state)
        if mode is None:
            raise ValueError('Explicit --live required before model access')
        if mode == 'live' and manifest['parent_model_execution'] != 'live':
            raise ValueError('A live E4 run requires a completed live E2 baseline')
        state['model_execution'] = mode
        if state['phase'] != 'prepared' or state['calls']:
            for row in state['calls']:
                if row['state'] == 'started':
                    row.update(state='unknown', usage_complete=False)
            return _finish(output, manifest, state, 'interrupted',
                ['Previous E4 owner ended without a completed receipt; no model or query was replayed.'], recovery=True)
        state['phase'] = 'running_model'
        _save_state(output, state)
        inputs = _read(output / 'original/input.json')
        requirement, candidate = _read(output / 'r2/requirement.json'), _read(output / 'r2/candidate.json')
        started = time.monotonic()
        snapshot, pending, error_type, interrupted = None, [], None, None
        status = 'unknown_generation'
        try:
            model = dict(manifest['model'], workspace=str(output / 'r2/model-workspace'))
            Path(model['workspace']).mkdir(mode=0o700, exist_ok=True)
            base = client if client is not None else _client({'model':model}, output / 'r2')
            proposal = propose_query_contract(requirement, candidate, inputs['registry'],
                _LoggedClient(base, output, state, dict(max_model_calls=2), {'trial_id':'time_basis--feedback-r2'}))
            _write(output / 'r2/proposal.json', proposal)
            pending = proposal['pending']
            if proposal['query_contract'] is None or pending:
                status = 'pending'
            else:
                plan = prepare_query(proposal['sql_proposal'], inputs['parameters'], proposal['query_contract'],
                                     max_rows=manifest['max_rows'])
                state['phase'] = 'running_execution'
                _save_state(output, state)
                _write(output / 'r2/execution-attempt.json', dict(state='started', query_sha256=plan['query_sha256']))
                snapshot = execute_query(plan, make_exact_fixture_fetcher(output / 'original/source.sqlite', load_case('time_basis')))
                _write(output / 'r2/snapshot.json', snapshot)
                _write(output / 'r2/execution-attempt.json', dict(state='returned', snapshot_sha256=snapshot['sha256']))
                status = 'executed'
        except BaseException as error:
            error_type = type(error).__name__
            status = ('interrupted' if not isinstance(error, Exception) else 'budget_exhausted' if isinstance(error, _BudgetExceeded)
                      else 'planning_rejected' if isinstance(error, ValueError) else
                      'unknown_execution' if state['phase'] == 'running_execution' else 'unknown_generation')
            pending = ['E4 synthetic processing did not complete: ' + error_type]
            if not isinstance(error, Exception):
                interrupted = error
        result = _finish(output, manifest, state, status, pending, snapshot, error_type, time.monotonic()-started)
        if interrupted is not None:
            raise interrupted
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--suite-job', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--prepare', action='store_true')
    modes.add_argument('--live', action='store_true')
    args = parser.parse_args(argv)
    if args.prepare:
        if args.suite_job is None:
            parser.error('--prepare requires --suite-job')
        result = prepare_feedback_experiment(args.suite_job, args.output)
    else:
        if args.suite_job is not None and str(args.suite_job.resolve()) != _read(args.output / 'manifest.json')['suite_job']:
            parser.error('--suite-job differs from the frozen E4 parent')
        result = run_feedback_experiment(args.output, live=True)
    visible = {key:result[key] for key in ('experiment_id','synthetic_inputs','parent_candidate_sha256','candidate_sha256')}
    visible.update({key:result[key] for key in ('state','score_before','score_after','primary_value_accuracy_delta','usage','html') if key in result})
    print(json.dumps(visible, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
