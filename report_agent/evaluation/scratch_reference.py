"""Reference-only actual isolated replay; static snapshots never authorize scores.

The installed public CLI executes each request in a fresh disposable job. This
adapter never imports an old replay result and never reads credential contents.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from .result_equivalence import _table
from report_agent.ingestion.finereport_xml import parse_finereport_xml


class ScratchReferenceUnavailable(ValueError):
    def __init__(self, reason, evidence):
        super().__init__(reason)
        self.evidence=evidence


def _read(path, expected=None, *, limit=16*1024*1024):
    path=Path(path)
    if not path.is_absolute() or path.is_symlink() or not path.is_file() or path.stat().st_size>limit:
        raise ValueError('Pinned absolute regular scratch reference file required')
    raw=path.read_bytes()
    digest=hashlib.sha256(raw).hexdigest()
    if expected is not None and digest!=expected:
        raise ValueError('Scratch reference input fingerprint mismatch')
    return raw,digest


def _canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,allow_nan=False)


def prepare_reference_job(record, request, *, dataset, raw_query):
    if request['artifact_role'] not in {'reference','reference_after'}:
        raise ValueError('Scratch replay is reference-only')
    if type(request.get('max_rows')) is not int or not 1<=request['max_rows']<=5000:
        raise ValueError('Finite broker request row budget required')
    if not isinstance(record,dict) or record.get('policy') not in {'diagnostic_replay_unscorable','native_bound_batch_measured'}:
        raise ValueError('Explicit registered scratch reference policy required')
    native_mode=record['policy']=='native_bound_batch_measured'
    if native_mode and not record.get('refresh_recipe_file'):
        raise ValueError('Native reference requires a fresh pinned input recipe')
    raw,template_sha=_read(record['job_file'],record['job_sha256'])
    job=json.loads(raw);base=Path(record['job_file']).parent
    absolute=lambda value:str((base/value).absolute())
    if (job['source_sha256']!=request['cpt_sha256'] or job['dataset']!=dataset or
            _canonical(job['parameters'])!=_canonical(request['context']['parameters'])):
        raise ValueError('Scratch reference job differs from frozen CPT/dataset/parameters')
    cpt=absolute(job['source_cpt']);cpt_raw,_=_read(cpt,request['cpt_sha256'])
    nodes=[n for n in parse_finereport_xml(cpt_raw).findall('./TableDataMap/TableData') if n.get('name')==dataset]
    if len(nodes)!=1 or nodes[0].findtext('Query','')!=raw_query:
        raise ValueError('Scratch reference job raw dataset query mismatch')
    parameter_resolution=None
    if native_mode:
        from report_agent.ingestion.effective_parameters import resolve_effective_parameters
        parameter_resolution=resolve_effective_parameters(cpt_raw,dataset,runtime_parameters=request['context']['parameters'])
        if (parameter_resolution['state']!='resolved' or
                _canonical(parameter_resolution['parameters'])!=_canonical(job['parameters'])):
            raise ValueError('Native reference requires exact original CPT effective runtime parameters')
    if bool(record.get('refresh_recipe_file'))!=bool(record.get('refresh_recipe_sha256')):
        raise ValueError('Scratch refresh recipe path and hash required together')
    if record.get('refresh_recipe_file'):
        _read(record['refresh_recipe_file'],record['refresh_recipe_sha256'])
    cap=job.get('max_rows',2000)
    if type(cap) is not int or not 1<=cap<=2000 or cap>request['max_rows']:
        raise ValueError('Scratch replay must preserve finite request result budget')
    timeout=job.get('timeout_seconds',120)
    if type(timeout) is not int or not 1<=timeout<=120:
        raise ValueError('Invalid finite scratch reference timeout')
    job['source_cpt']=cpt
    for key in ['source_context_file','source_options_file']:
        if job.get(key):job[key]=absolute(job[key])
    for snapshot in job['snapshots']:snapshot['file']=absolute(snapshot['file'])
    if native_mode:
        job['native_captures_file']=absolute(job['native_captures_file'])
        _read(job['native_captures_file'],job['native_captures_sha256'])
        clock=request['context'].get('measured_execution')
        from .native_batch_compile import apply_measured_clock
        apply_measured_clock('SELECT GETDATE() AS clock_validation',clock)
        if clock is None:
            raise ValueError('Native scored scenario requires an explicit common evaluator clock')
        if job.get('clock_context') is not None and job['clock_context']!=clock:
            raise ValueError('Pinned native clock differs from requested common context')
        job['clock_context']=clock
    instance=job['scratch_instance']
    if (instance.get('host')!='127.0.0.1' or type(instance.get('port')) is not int or
            not 1024<=instance['port']<=65535 or instance['port']==1433 or instance.get('autostart') is not False):
        raise ValueError('Independent existing loopback scratch instance required')
    instance['admin_credentials_file']=absolute(instance['admin_credentials_file'])
    root=Path(record['artifact_root'])
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():
        raise ValueError('Existing absolute private scratch artifact root required')
    return job,{'job_template_file':record['job_file'],'job_template_sha256':template_sha,
        'raw_query_sha256':hashlib.sha256(raw_query.encode()).hexdigest(),
        'source_cpt_sha256':request['cpt_sha256'],'dataset':dataset,
        'source_context_file':job['source_context_file'],'source_context_sha256':job['source_context_sha256'],
        'source_options_file':job.get('source_options_file'),'source_options_sha256':job.get('source_options_sha256'),
        'snapshot_inputs':[{'table':s['table'],'sha256':s['sha256']} for s in job['snapshots']],
        'clock_mode':'shared_evaluator_anchor' if native_mode else 'anchored_source_clock_with_elapsed_runtime',
        'reference_policy':record['policy'],
        'effective_parameter_resolution':parameter_resolution,
        'source_equivalence_verified':False,'comparison_authorized':False,
        'comparison_unavailable_reason':'live_snapshot_coherence_unverified'}


def _typed_output(output, budget):
    """Use actual native descriptor families; reject lossy/unknown families."""
    names=output['columns'];metadata=output['native_column_metadata'];rows=output['rows']
    if (not names or any(not isinstance(n,str) or not n for n in names) or
            len({n.casefold() for n in names})!=len(names) or
            len(metadata)!=len(names) or [m['name'] for m in metadata]!=names or
            output.get('complete') is not True or output.get('truncated') is not False or
            type(output.get('exact_row_count')) is not int or output['exact_row_count']!=len(rows) or len(rows)>budget):
        raise ValueError('Incomplete or unbound native scratch output')
    families={'builtins.str':'text','builtins.int':'integer','builtins.bool':'boolean',
              'decimal.Decimal':'decimal','datetime.date':'date','datetime.datetime':'datetime','builtins.bytes':'binary'}
    columns=[]
    for m in metadata:
        kind=families.get(m['python_type'])
        if kind is None or kind=='datetime' and (type(m.get('scale')) is not int or not 0<=m['scale']<=6):
            raise ValueError('Unsupported or potentially lossy native scratch type')
        columns.append({'name':m['name'],'type':kind})
    def cell(value,kind):
        if value is None:return None
        if kind in {'text','integer','boolean'}:
            wanted={'text':str,'integer':int,'boolean':bool}[kind]
            if type(value) is not wanted:raise ValueError('Native value/descriptor mismatch')
            return value
        family={'decimal':'decimal','date':'date','datetime':'datetime','binary':'bytes'}[kind]
        if not isinstance(value,dict) or value.get('physical_python_type')!=family:
            raise ValueError('Native tagged value/descriptor mismatch')
        return value['hex'] if kind=='binary' else value['exact'] if kind=='decimal' else value['iso']
    converted=[]
    for row in rows:
        if not isinstance(row,list) or len(row)!=len(columns):raise ValueError('Invalid native output row width')
        converted.append([cell(v,c['type']) for v,c in zip(row,columns)])
    table={'columns':columns,'rows':converted};_table(table,budget)
    return table


def execute_scratch_reference(record, request, *, dataset, raw_query):
    job,evidence=prepare_reference_job(record,request,dataset=dataset,raw_query=raw_query)
    native_mode=record['policy']=='native_bound_batch_measured'
    attempt=Path(tempfile.mkdtemp(prefix=request['artifact_role']+'-',dir=record['artifact_root']))
    if record.get('refresh_recipe_file'):
        from .scratch_refresh import refresh_scratch_inputs
        source_binding={'source_cpt_sha256':request['cpt_sha256'],'dataset':dataset,
                        'source_query_sha256':evidence['raw_query_sha256']}
        try:
            fresh=refresh_scratch_inputs(record['refresh_recipe_file'],record['refresh_recipe_sha256'],
                attempt/'refresh',parameters=request['context']['parameters'],source_binding=source_binding)
            if (fresh.get('state')!='fresh_scoped_inputs_captured' or fresh.get('source_binding')!=source_binding or
                    fresh.get('comparison_authorized') is not False or fresh.get('database_modified') is not False or
                    fresh.get('recipe_sha256')!=record['refresh_recipe_sha256'] or
                    fresh.get('parameters_sha256')!=hashlib.sha256(json.dumps(request['context']['parameters'],ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()):
                raise ValueError('Fresh scratch manifest binding or comparison policy mismatch')
            expected_tables=[item['table'] for item in job['snapshots']]
            actual_tables=[item['table'] for item in fresh['snapshots']]
            if (not expected_tables or len(set(actual_tables))!=len(actual_tables) or
                    set(actual_tables)!=set(expected_tables)):
                raise ValueError('Fresh scratch inputs differ from pinned job object closure')
            for key in ['source_context_file','source_context_sha256','source_options_file','source_options_sha256']:
                job[key]=fresh[key]
            job['snapshots']=[{k:item[k] for k in ['file','sha256','table','max_rows']} for item in fresh['snapshots']]
            manifest=attempt/'refresh/manifest.json'
            raw,manifest_sha=_read(manifest)
            if json.loads(raw)!=fresh:raise ValueError('Fresh scratch manifest file mismatch')
            evidence.update(refresh_recipe_file=record['refresh_recipe_file'],refresh_recipe_sha256=record['refresh_recipe_sha256'],
                refresh_manifest_file=str(manifest),refresh_manifest_sha256=manifest_sha,
                snapshot_inputs=[{'table':v['table'],'sha256':v['sha256']} for v in job['snapshots']],
                source_context_file=job['source_context_file'],source_context_sha256=job['source_context_sha256'],
                source_options_file=job['source_options_file'],source_options_sha256=job['source_options_sha256'])
        except Exception as error:
            evidence.update(attempt_directory=str(attempt),failure_type=type(error).__name__)
            failure=attempt/'refresh/failure.json'
            if failure.exists():evidence.update(refresh_failure_file=str(failure),refresh_failure_sha256=hashlib.sha256(failure.read_bytes()).hexdigest())
            raise ScratchReferenceUnavailable('Scratch reference live input refresh failed',evidence) from error
    job['output']=str(attempt/'execution');actual=attempt/'job.json'
    actual.write_text(json.dumps(job,ensure_ascii=False,indent=2),encoding='utf8');actual.chmod(0o600)
    actual_sha=hashlib.sha256(actual.read_bytes()).hexdigest()
    script=Path(__file__).resolve().parents[2]/('scripts/replay_native_batch.py' if native_mode else 'scripts/replay_scratch_program.py')
    code_files=[Path(__file__),Path(__file__).with_name('scratch_control.py'),
        Path(__file__).with_name('scratch_control_runtime.py'),Path(__file__).with_name('scratch_jobs.py'),
        Path(__file__).with_name('scratch_snapshots.py'),script]
    if native_mode:
        code_files.extend([Path(__file__).with_name('native_batch_compile.py'),Path(__file__).with_name('native_batch_execute.py'),
            Path(__file__).with_name('native_reference.py'),
            Path(__file__).with_name('scratch_refresh.py'),
            Path(__file__).resolve().parents[1]/'connectors/source_context.py',
            Path(__file__).resolve().parents[2]/'scripts/replay_scratch_program.py'])
    code_hashes={str(path.resolve()):hashlib.sha256(path.read_bytes()).hexdigest() for path in code_files}
    evidence.update(attempt_directory=str(attempt),actual_job_sha256=actual_sha,
        replay_cli_sha256=hashlib.sha256(script.read_bytes()).hexdigest(),replay_code_sha256=code_hashes,
        source_program_sha256=hashlib.sha256(raw_query.strip().encode()).hexdigest(),
        source_program_text_policy='CPT parser strips outer whitespace; original raw query remains separately pinned')
    try:
        with (attempt/'replay.log').open('wb') as log:
            run=subprocess.run([sys.executable,str(script),'--job',str(actual),'--live'],
                stdin=subprocess.DEVNULL,stdout=log,stderr=log,timeout=job.get('timeout_seconds',120)+120,check=False,shell=False)
        evidence['replay_exit_code']=run.returncode
        result_path=attempt/'execution/result.json'
        if run.returncode!=0 or not result_path.exists():
            failure=attempt/'execution/failure.json'
            if failure.exists():evidence.update(native_failure_file=str(failure),native_failure_sha256=hashlib.sha256(failure.read_bytes()).hexdigest())
            raise ScratchReferenceUnavailable('Scratch reference actual replay failed; no typed result certified',evidence)
        raw,result_sha=_read(result_path);native=json.loads(raw)
        evidence.update(native_result_file=str(result_path),native_result_sha256=result_sha)
        evidence.update(native_source_program_sha256=native.get('source_sha256'),
            source_order_semantics_verified=native.get('source_order_semantics_verified'),
            source_data_snapshot_consistency_verified=native.get('source_data_snapshot_consistency_verified'))
        if (native.get('job_sha256')!=actual_sha or native.get('source_cpt_sha256')!=request['cpt_sha256'] or
                native.get('dataset')!=dataset or native.get('source_sha256')!=evidence['source_program_sha256'] or
                native.get('source_context_sha256')!=job['source_context_sha256'] or
                native.get('scratch_job_cleaned') is not True or
                native.get('company_program_executed') is not False or native.get('source_equivalence_verified') is not False):
            raise ValueError('Actual scratch replay receipt binding or isolation mismatch')
        if native_mode:
            if (native.get('state')!='native_bound_batch_executed' or native.get('native_batch_executed') is not True
                    or native.get('native_captures_sha256')!=job['native_captures_sha256']
                    or native.get('source_options_sha256')!=job['source_options_sha256']
                    or native.get('comparison_authorized') is not False):
                raise ValueError('Actual native reference binding or provisional policy mismatch')
            from .native_reference import verify_native_attempt
            evidence.update(verify_native_attempt(job, native, evidence))
        evidence['actual_outputs']=[{k:o.get(k) for k in ['complete','truncated','exact_row_count','native_column_metadata','executed_output_select_sha256']} for o in native.get('outputs',[])]
        if len(native.get('outputs',[]))!=1:
            raise ScratchReferenceUnavailable('Scratch reference returned no supported tabular result',evidence)
        table=_typed_output(native['outputs'][0],request['max_rows'])
        _read(record['job_file'],record['job_sha256']);_read(job['source_cpt'],request['cpt_sha256'])
        for filename,digest in code_hashes.items():_read(filename,digest)
        return {'cpt_sha256':request['cpt_sha256'],'context':request['context'],'complete':True,'truncated':False,
                'views':{request['views'][0]['id']:table},'scripts_executed':False,
                'company_program_executed':False,'scratch_program_executed':True,
                'comparison_authorized':False,'comparison_unavailable_reason':'live_snapshot_coherence_unverified',
                'source_equivalence_verified':False,'source_data_snapshot_consistency_verified':False,
                'execution_provenance':{request['views'][0]['id']:{'dataset':dataset,'role':request['artifact_role'],
                    'scratch_reference_replay':evidence}},'artifact_role':request['artifact_role']}
    except ScratchReferenceUnavailable:raise
    except Exception as error:
        evidence['failure_type']=type(error).__name__
        raise ScratchReferenceUnavailable('Scratch reference replay is unavailable or unsupported',evidence) from error
