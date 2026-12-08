"""Bounded subprocess orchestration of the formal catalog benchmark.

All generation children terminate before any evaluation child starts. This layer
never loads evaluator jobs, changes model settings, or manufactures scores.
"""
import math
import hashlib
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from pathlib import Path

from .result_job import digest, read, write


def _save(path, value):
    temporary = path.with_suffix('.tmp')
    write(temporary, value)
    temporary.replace(path)


def run_child(command, log, timeout):
    """Return terminal only after the invocation supervisor reaps its whole tree."""
    from report_agent.agents.owned_process import run_owned_process, ProcessOwnershipError
    with Path(log).open('xb') as stream:
        try:
            result = run_owned_process(command, stdout=stream, stderr=subprocess.STDOUT, timeout=timeout)
            return {'state': 'complete' if result.returncode == 0 else 'failed',
                    'returncode': result.returncode, 'pid': result.supervisor_pid,
                    'command_pid': result.command_pid, 'alive': False,
                    'cleanup_verified': True, 'ownership': 'linux_invocation_subreaper'}
        except subprocess.TimeoutExpired as error:
            return {'state': 'timed_out', 'returncode': None,
                    'pid': error.supervisor_pid, 'command_pid': error.command_pid,
                    'alive': False, 'cleanup_verified': True,
                    'ownership': 'linux_invocation_subreaper'}
        except ProcessOwnershipError as error:
            return {'state': 'termination_failed', 'returncode': None,
                    'pid': error.supervisor_pid, 'alive': error.supervisor_alive,
                    'cleanup_verified': False, 'ownership': 'unverified',
                    'ownership_receipt': error.status_file}


def _validate(path, *, allow_existing=False):
    job = read(path)
    workers = job.get('max_workers', 2)
    if type(workers) is not int or not 1 <= workers <= 3:
        raise ValueError('max_workers must be between 1 and 3')
    timeout = job.get('case_timeout_seconds', 7200)
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('Finite positive case_timeout_seconds required')
    output = Path(job['output'])
    if not output.is_absolute(): raise ValueError('Absolute private output required')
    output = output.resolve()
    if output.exists() and not allow_existing: raise FileExistsError(output)
    if allow_existing and not output.is_dir(): raise FileNotFoundError(output)
    runtime = job['runtime']
    from report_agent.orchestration.single_model import require_single_model
    require_single_model(runtime.get('architecture','monolithic_c'))
    for key, cap in [('table_budget', 20), ('max_schema_records', 5000)]:
        value = runtime.get(key, cap)
        if type(value) is not int or not 1 <= value <= cap: raise ValueError('Invalid '+key)
    if 'timeout_seconds' in runtime:
        value = runtime['timeout_seconds']
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError('Invalid runtime timeout_seconds')
    def file(value):
        resolved = (path.parent/value).resolve()
        if not resolved.is_file(): raise FileNotFoundError(resolved)
        return str(resolved)
    job['transport_config'] = file(job['transport_config'])
    cases = job['cases']; ids = set()
    if not isinstance(cases, list) or not cases: raise ValueError('Nonempty cases required')
    for case in cases:
        case_id = case['case_id']
        if not isinstance(case_id, str) or not re.fullmatch('[A-Za-z0-9_-]+', case_id) or case_id.casefold() in ids:
            raise ValueError('Unique safe case IDs required')
        ids.add(case_id.casefold())
        if not isinstance(case['name'], str) or not case['name']: raise ValueError('Case name required')
        for key in ('source_cpt', 'evaluation_job'):
            if key not in case or not isinstance(case[key], str) or not case[key]:
                raise ValueError('Required case file: '+key)
            # Existence only for evaluation jobs: never inspect GT/config
            # contents before the global generation barrier.
            case[key] = file(case[key])
        for key in ('source_contracts_file','requirements_file','human_guides_file','feedback_resolution_file'):
            if key in case:
                value=case[key]
                if type(value) is not str or not value.strip() or '\x00' in value:
                    raise ValueError('Invalid optional source metadata path: '+key)
                # Availability belongs to the source-only generator/outer case
                # delivery boundary. Resolve without opening auxiliary files.
                case[key]=str((path.parent/value).resolve())
        if digest(case['source_cpt']) != case['source_sha256']: raise ValueError('Source fingerprint mismatch')
    return job, output, workers, timeout


def _summary(records, complete):
    rows = []
    for record in records:
        row = dict(record)
        child = Path(row['output'])/'progress.json'
        if child.is_file():
            try:
                packet = read(child)
                match = next(r for r in packet['cases'] if r['case_id'] == row['case_id'])
                row['result'] = match
            except (ValueError, KeyError, StopIteration, TypeError, OSError):
                row['receipt_error'] = 'invalid_child_progress'
        result = row.get('result', {})
        evaluated = row.get('evaluation_process', {}).get('state') == 'complete'
        fields = result.get('field_score') or {}
        row.update(primary_metric='value_overlap_accuracy',
                   primary_score=result.get('primary_score') if evaluated and result.get('primary_metric')=='value_overlap_accuracy' else None,
                   correct_fields=fields.get('correct_fields') if evaluated else None,
                   reference_fields=fields.get('expected_fields') if evaluated else None)
        rows.append(row)
    scored = [r['primary_score'] for r in rows if r['primary_score'] is not None]
    strict = [r['result']['field_accuracy'] for r in rows
              if r.get('evaluation_process', {}).get('state') == 'complete'
              and r.get('result', {}).get('field_accuracy') is not None]
    denominator_complete = all(r['reference_fields'] is not None and r['correct_fields'] is not None for r in rows)
    return {'phase': 'complete' if complete else 'running', 'scheduled_cases': len(rows),
            'primary_metric': 'value_overlap_accuracy', 'primary_scored_cases': len(scored),
            'primary_evaluation_coverage': len(scored)/len(rows),
            'field_evaluation_coverage': len(strict)/len(rows),
            'mean_primary_score': sum(scored)/len(rows) if len(scored) == len(rows) else None,
            'mean_observed_field_accuracy': sum(strict)/len(strict) if strict else None,
            'correct_fields': sum(r['correct_fields'] for r in rows) if denominator_complete else None,
            'reference_fields': sum(r['reference_fields'] for r in rows) if denominator_complete else None,
            'cases': rows}


def _json_sha(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,
        separators=(',',':'),allow_nan=False).encode()).hexdigest()


def _case_runner(job):
    default=Path(__file__).resolve().parents[2]/'scripts'/'run_catalog_benchmark.py'
    record=job.get('case_runner')
    if record is None:
        return {'script':str(default),'sha256':digest(default)}
    if (not isinstance(record,dict) or set(record)!={'script','sha256'}
            or not isinstance(record['script'],str) or not Path(record['script']).is_absolute()
            or Path(record['script']).is_symlink()
            or Path(record['script']).name!='run_catalog_benchmark.py'
            or not isinstance(record['sha256'],str) or not re.fullmatch('[a-f0-9]{64}',record['sha256'])
            or digest(record['script'])!=record['sha256']):
        raise ValueError('Pinned absolute formal case runner required')
    return dict(record)


def _checkpoint_generation(job,path,records,output,entrypoint):
    saved=[]
    for record in records:
        item=dict(record)
        progress=Path(item['output'])/'progress.json'
        if progress.is_file():
            item['generation_progress_file']=str(progress)
            item['generation_progress_sha256']=digest(progress)
        saved.append(item)
    checkpoint={'schema_version':1,'phase':'generation_complete',
        'job_file':str(path),'job_sha256':digest(path),'normalized_job_sha256':_json_sha(job),
        'case_runner':entrypoint,'controller_sha256':digest(__file__),'cases':saved,
        'new_generation':True,'evaluation_started':False}
    with (output/'generation-checkpoint.json').open('x',encoding='utf8') as stream:
        json.dump(checkpoint,stream,ensure_ascii=False,indent=2)
    return checkpoint


def _resume_generation(job,path,output,entrypoint,*,injected_runner,
                       expected_controller_fingerprint=None):
    checkpoint=read(output/'generation-checkpoint.json')
    if (checkpoint.get('schema_version')!=1 or checkpoint.get('phase')!='generation_complete'
            or checkpoint.get('job_file')!=str(path) or checkpoint.get('job_sha256')!=digest(path)
            or checkpoint.get('normalized_job_sha256')!=_json_sha(job)
            or checkpoint.get('case_runner')!=entrypoint
            or checkpoint.get('controller_sha256')!=(expected_controller_fingerprint or digest(__file__))
            or checkpoint.get('new_generation') is not True
            or checkpoint.get('evaluation_started') is not False):
        raise ValueError('Frozen generation checkpoint/job/runner changed')
    records=checkpoint.get('cases')
    if (not isinstance(records,list) or len(records)!=len(job['cases'])
            or [r.get('case_id') for r in records]!=[c['case_id'] for c in job['cases']]):
        raise ValueError('Complete frozen generation inventory required')
    if not injected_runner and (not sys.platform.startswith('linux') or not Path('/proc').is_dir()):
        raise ValueError('Actual generation process verification requires Linux procfs')
    # All validation finishes before any evaluation child can be dispatched.
    for record,case in zip(records,job['cases']):
        expected_directory=output/case['case_id']
        if (record.get('job')!=str(expected_directory/'job.json')
                or record.get('output')!=str(expected_directory/'run')
                or digest(record['job'])!=record.get('job_sha256')):
            raise ValueError('Frozen generation child job changed')
        process=record.get('generation_process',{})
        if (process.get('state') not in {'complete','failed','timed_out'}
                or process.get('alive') is not False or process.get('cleanup_verified') is not True):
            raise ValueError('Every generation invocation tree must be terminal and cleaned')
        for key in ('pid','command_pid'):
            pid=process.get(key)
            if pid is None and injected_runner:continue
            if (type(pid) is not int or pid<=0
                    or (Path('/proc')/str(pid)).exists()):
                raise ValueError('Generation process is live or its identity is unverified')
        if (expected_directory/'evaluate.log').exists():
            raise ValueError('Evaluation already attempted; preserve it and use a separate replay')
        if process['state']=='complete':
            progress=Path(record.get('generation_progress_file',''))
            if (progress!=Path(record['output'])/'progress.json'
                    or digest(progress)!=record.get('generation_progress_sha256')):
                raise ValueError('Frozen generation progress changed')
            child=read(progress)
            if child.get('generation_complete') is not True or len(child.get('cases',[]))!=1:
                raise ValueError('Generation child is incomplete')
            generated=child['cases'][0]
            if (generated.get('case_id')!=case['case_id'] or not generated.get('delivered_file')
                    or digest(generated['delivered_file'])!=generated.get('delivered_sha256')):
                raise ValueError('Fresh delivered CPT missing or changed')
    return records


def run_parallel(job_path, *, phase='all', runner=None):
    """Run a fresh batch, or evaluate its explicitly stopped generation phase.

    ``generate`` never loads evaluator contents or dispatches evaluation. The
    same immutable batch paths resume with ``evaluate`` only after full cleanup
    and artifact validation; reference configs at those paths can be audited and
    updated between phases. ``all`` preserves the existing uninterrupted mode.
    """
    if phase not in {'generate','evaluate','all'}:raise ValueError('Invalid phase')
    path=Path(job_path).resolve()
    job,output,workers,timeout=_validate(path,allow_existing=phase=='evaluate')
    if phase!='all' and job.get('replay_from') is not None:
        raise ValueError('Explicit fresh phases cannot use replay_from')
    entrypoint=_case_runner(job)
    injected_runner=runner is not None
    runner=runner or run_child
    if phase=='evaluate':
        if (output/'evaluation-invocation.json').exists():
            raise FileExistsError(output/'evaluation-invocation.json')
        records=_resume_generation(job,path,output,entrypoint,injected_runner=injected_runner)
        # Exclusive, retained receipt prevents duplicate concurrent evaluation
        # or an uncertain partially completed invocation being silently retried.
        with (output/'evaluation-invocation.json').open('x',encoding='utf8') as stream:
            json.dump({'phase':'evaluate','controller_pid':os.getpid(),
                'generation_checkpoint_sha256':digest(output/'generation-checkpoint.json')},stream)
    else:
        output.mkdir(parents=True,exist_ok=False)
        records=[]
        for case in job['cases']:
            directory=output/case['case_id'];directory.mkdir()
            child={k:v for k,v in job.items() if k not in
                {'cases','max_workers','case_timeout_seconds','case_runner'}}
            child.update(cases=[case],output=str(directory/'run'))
            child_path=directory/'job.json';write(child_path,child)
            records.append({'case_id':case['case_id'],'job':str(child_path),
                'job_sha256':digest(child_path),'output':child['output']})
    def snapshot(complete=False):
        result=_summary(records,complete)
        result.update(requested_phase=phase,case_runner=entrypoint,controller_sha256=digest(__file__))
        if complete and phase=='generate':result['phase']='generation_complete'
        _save(output/'progress.json',result)
        return result
    snapshot()
    replay=job.get('replay_from')
    if replay is not None:
        _prepare_frozen_replay(replay,records,job['cases'],path.parent,output)
        snapshot()
    phases=('generate',) if phase=='generate' else ('evaluate',) if phase=='evaluate' or replay is not None else ('generate','evaluate')
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for current_phase in phases:
            if current_phase=='evaluate' and any(r['generation_process'].get('alive') or
                    r['generation_process'].get('cleanup_verified') is False for r in records):
                raise RuntimeError('Generation tree alive or cleanup unverified; evaluation barrier remains closed')
            pending={}
            for record in records:
                if current_phase=='evaluate' and record['generation_process']['state']!='complete':continue
                if digest(record['job'])!=record['job_sha256']:
                    raise ValueError('Frozen child job changed')
                if digest(entrypoint['script'])!=entrypoint['sha256']:
                    raise ValueError('Pinned formal case runner changed')
                command=[sys.executable,entrypoint['script'],'--job',record['job'],'--phase',current_phase]
                future=pool.submit(runner,command,Path(record['job']).parent/(current_phase+'.log'),timeout)
                pending[future]=record
            while pending:
                done,_=wait(pending,timeout=2,return_when=FIRST_COMPLETED)
                for future in done:
                    record=pending.pop(future)
                    try:receipt=future.result()
                    except Exception as exc:receipt={'state':'failed','error_type':type(exc).__name__,
                        'returncode':None,'cleanup_verified':False}
                    record[('generation' if current_phase=='generate' else 'evaluation')+'_process']=receipt
                snapshot()
    if phase=='generate':_checkpoint_generation(job,path,records,output,entrypoint)
    result=snapshot(True)
    _save(output/'summary.json',result)
    return result


def _verify_replay_checkpoint(record,source,old,base):
    """Verify historical controller bytes before reusing the full resume gate."""
    if (not isinstance(record,dict) or set(record)!={'file','sha256','controller_file'}
            or any(not isinstance(record[key],str) or not record[key] for key in record)
            or not re.fullmatch('[a-f0-9]{64}',record['sha256'])):
        raise ValueError('Pinned generation checkpoint and historical controller required')
    checkpoint_path=(base/record['file']).resolve()
    controller=(base/record['controller_file']).resolve()
    if (checkpoint_path!=source.parent/'generation-checkpoint.json'
            or digest(checkpoint_path)!=record['sha256']
            or controller.name!='parallel_catalog.py'
            or Path(base/record['controller_file']).is_symlink()):
        raise ValueError('Frozen generation checkpoint/controller changed')
    checkpoint=read(checkpoint_path);fingerprint=digest(controller)
    if (checkpoint.get('controller_sha256')!=fingerprint
            or old.get('controller_sha256')!=fingerprint):
        raise ValueError('Historical controller fingerprint does not match sealed generation')
    path=Path(checkpoint['job_file'])
    job,output,_,_=_validate(path,allow_existing=True)
    entrypoint=_case_runner({'case_runner':checkpoint['case_runner']})
    if (output!=source.parent or ('case_runner' in job and _case_runner(job)!=entrypoint)):
        raise ValueError('Frozen generation job/output/runner changed')
    sealed=_resume_generation(job,path,output,entrypoint,injected_runner=False,
        expected_controller_fingerprint=fingerprint)
    rows=old.get('cases',[])
    if len(rows)!=len(sealed) or any(any(row.get(key)!=saved.get(key) for key in
            ('case_id','job','job_sha256','output','generation_process'))
            for row,saved in zip(rows,sealed)):
        raise ValueError('Generation progress differs from sealed checkpoint')
    return {'file':str(checkpoint_path),'sha256':record['sha256'],
        'controller_file':str(controller),'controller_sha256':fingerprint}


def _prepare_frozen_replay(replay,records,cases,base,output):
    """Reuse frozen real generation only after its global barrier is verified.

    This never runs or re-prompts a model. Old outputs remain immutable; new
    evaluation jobs/receipts live under the new run. Both source generation
    provenance and changed evaluator configuration are explicit.
    """
    from .catalog_batch import _hash
    if not sys.platform.startswith('linux') or not Path('/proc').is_dir():
        raise ValueError('Frozen process absence verification requires Linux procfs')
    if (not isinstance(replay,dict) or set(replay) not in
            ({'progress_file','sha256'},{'progress_file','sha256','generation_checkpoint'})):
        raise ValueError('Pinned completed generation progress required for replay')
    source=(base/replay['progress_file']).resolve()
    if digest(source)!=replay['sha256']:
        raise ValueError('Frozen generation progress changed')
    old=read(source)
    rows=old.get('cases',[])
    phase=old.get('phase')
    if phase not in {'complete','generation_complete'} or len(rows)!=len(cases) or old.get('scheduled_cases')!=len(cases):
        raise ValueError('All frozen generation cases must be terminal before replay')
    checkpoint=None
    if phase=='generation_complete' or 'generation_checkpoint' in replay:
        checkpoint=_verify_replay_checkpoint(replay.get('generation_checkpoint'),source,old,base)
    by_id={r['case_id']:r for r in rows}
    if len(by_id)!=len(rows) or set(by_id)!={c['case_id'] for c in cases}:
        raise ValueError('Replay must retain the complete frozen case inventory')
    verified=[]
    # Validate EVERY old generation before creating any evaluable child state.
    for record,case in zip(records,cases):
        prior=by_id[case['case_id']];process=prior['generation_process']
        if (process.get('state')!='complete' or process.get('alive') is not False
                or process.get('cleanup_verified') is not True):
            raise ValueError('Frozen generation barrier is not proven terminal')
        for key in ('pid','command_pid'):
            pid=process.get(key)
            if pid is not None and (type(pid) is not int or pid<=0 or (Path('/proc')/str(pid)).exists()):
                raise ValueError('Frozen generation process is live or cannot be identified')
        old_job=Path(prior['job'])
        if digest(old_job)!=prior['job_sha256']:
            raise ValueError('Frozen generation child job changed')
        original=read(old_job)['cases']
        if (len(original)!=1 or original[0]['case_id']!=case['case_id']
                or original[0]['source_sha256']!=case['source_sha256']
                or digest(original[0]['source_cpt'])!=case['source_sha256']):
            raise ValueError('Replay source differs from frozen generation')
        child=read(Path(prior['output'])/'progress.json')
        if child.get('generation_complete') is not True or len(child.get('cases',[]))!=1:
            raise ValueError('Frozen generation child is incomplete')
        generated=child['cases'][0]
        if (generated.get('case_id')!=case['case_id'] or not generated.get('delivered_file')
                or digest(generated['delivered_file'])!=generated['delivered_sha256']):
            raise ValueError('Frozen delivery changed or missing')
        verified.append((record,case,prior,child))
    for record,case,prior,child in verified:
        target=Path(record['output']);target.mkdir();(target/case['case_id']).mkdir()
        generation=dict(child['cases'][0])
        for key in ('evaluation','score','field_accuracy','field_score','primary_score',
                    'primary_metric','difference_export_error'):
            generation.pop(key,None)
        child={**child,'source_manifest_hash':_hash([case]),'phase':'evaluate',
            'cases':[generation],
            'frozen_generation_replay':{'source_progress_file':str(source),'source_progress_sha256':replay['sha256'],
                'generation_checkpoint':checkpoint,
                'source_child_progress_file':str(Path(prior['output'])/'progress.json'),
                'source_generation_process':prior['generation_process'],'new_model_calls':0}}
        write(target/'progress.json',child)
        record['generation_process']={'state':'complete','returncode':0,'alive':False,
            'cleanup_verified':True,'generation_reused':True,'new_model_calls':0,
            'source_generation_process':prior['generation_process']}
    _save(output/'frozen-generation-replay.json',{'source_progress_file':str(source),
        'source_progress_sha256':replay['sha256'],'cases':len(verified),'new_model_calls':0,
        'generation_checkpoint':checkpoint,
        'all_generation_processes_absent':True,'source_outputs_modified':False})
