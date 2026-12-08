"""Private file-driven CPT evaluation, with an explicit trusted executor seam."""
import hashlib,json,re,subprocess,sys,time
from pathlib import Path
from .result_equivalence import compare_receipts, _table
from .field_accuracy import compare_fields
from .view_scope import candidate_only_scope, reference_only_scope, scope_field_metrics
from report_agent.ingestion.cpt import parse_cpt

def read(path, limit=64*1024*1024):
    path=Path(path)
    if path.stat().st_size>limit:raise ValueError('Benchmark artifact exceeds byte budget')
    return json.loads(path.read_text(encoding='utf-8-sig'))

def write(path, value):
    Path(path).write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf8')

def digest(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def check_frozen_reference(frozen, receipts, *, reference_sha, context, views, max_rows):
    """Compare full typed reference relations, never just version labels/counts."""
    checks={role:compare_receipts(frozen,packet,reference_sha=reference_sha,
                candidate_sha=reference_sha,context=context,views=views,max_rows=max_rows)
            for role,packet in receipts.items() if role in {'reference','reference_after'}}
    passed=bool(checks) and all(c.get('state')=='passed' and c.get('score')==100 for c in checks.values())
    return {'passed':passed,'reason':None if passed else 'reference_cohort_drift_or_unverified',
            'checks':checks,'transactional_snapshot_claimed':False}


def attach_primary_field_score(result):
    """Primary progress gives proportional value credit; strict metrics remain."""
    fields = result.get('field_metrics') or {}
    result['primary_metric'] = 'value_overlap_accuracy'
    result['primary_score_version'] = 'proportional-values-v1'
    result['field_score'] = {
        'metric_version': fields.get('metric_version', 'field-accuracy-v1'),
        'correct_fields': fields.get('correct_fields'),
        'expected_fields': fields.get('expected_fields') if fields.get('expected_field_denominator_complete') else None,
        'known_expected_fields': fields.get('known_expected_fields', fields.get('expected_fields')),
        'evaluated_fields': fields.get('evaluated_fields'),
        'accuracy': result.get('field_accuracy'),
        'observed_accuracy': fields.get('observed_field_accuracy'),
        'measurement_coverage': fields.get('evaluation_coverage'),
        'definition': 'Matching reference result fields / all reference fields; without unique keys, values are marginal multiset evidence',
        'field_association_policy': 'keyed' if fields.get('views') and all(v.get('comparison_scope')=='unique_business_key' for v in fields['views']) else 'marginal_or_missing_interface',
        'record_correctness_verified': result.get('score')==100 and result.get('field_accuracy')==100,
    }
    from .scorecard import build_scorecard
    result['scorecard'] = build_scorecard(result)
    result['primary_score'] = result['scorecard']['value_overlap_accuracy']
    return result


_BROKER_CATEGORIES=frozenset({'sql_permission_denied','sql_unknown_column','sql_unknown_object',
    'license_restriction','transport_unavailable','response_protocol_error','upstream_unclassified',
    'broker_validation_failed','broker_execution_failed','unregistered_physical_resource',
    'unverified_connection_mapping','unmapped_view','unsafe_reference_program',
    'unsupported_static_parameters','reference_fingerprint_mismatch','target_identity_mismatch',
    'artifact_fingerprint_mismatch','unsupported_sql_function','preview_column_limit',
    'resource_route_policy_invalid','resource_route_proof_invalid','resource_route_coverage_missing'})


def _safe_upstream_code(value):
    # Accept numeric service error IDs and two known transport codes, not arbitrary
    # identifiers: an alphanumeric token could itself contain a secret.
    if type(value) is int:
        return str(value) if 0<=value<=2147483647 else None
    if isinstance(value,str):
        if value in {'client_timeout','transport_failure','FR21300070'}:return value
        if len(value)<=10 and re.fullmatch(r'0|[1-9][0-9]*',value) and int(value)<=2147483647:return value
    return None


def _failure_diagnostic(output, stage, error, request=None, response=None):
    """Keep raw diagnostics private; export only fixed codes and artifact hashes."""
    category=('executor_timeout' if isinstance(error,subprocess.TimeoutExpired) else
              'executor_nonzero_exit' if isinstance(error,subprocess.CalledProcessError) else
              'invalid_executor_receipt' if stage.endswith('_receipt_validation') else
              'artifact_validation_failure' if stage=='artifact_validation' else
              'measurement_contract_failure' if stage=='comparison' else 'framework_or_environment_failure')
    safe={'category':category,'stage':stage}
    private={'stage':stage,'error_type':type(error).__name__,'error_message':str(error)}
    if isinstance(error,subprocess.CalledProcessError):safe['exit_code']=error.returncode
    if request and request.exists():
        req=read(request)
        safe.update(artifact_role=req['artifact_role'],cpt_sha256=req['cpt_sha256'],
                    request_sha256=digest(request))
        private['request_artifact']=request.name
        safe['skipped_roles']=[r for r in ['reference','candidate','reference_after']
                               if not (output/(r+'-request.json')).exists()]
        safe['skip_reason']='reference_bracket_not_completed'
    if response and response.exists():
        safe.update(receipt_artifact=response.name,receipt_sha256=digest(response))
        try:
            packet=read(response)
            if not isinstance(packet,dict):raise ValueError('Receipt must be an object')
            private['broker_diagnostics']={k:packet[k] for k in
                ['state','reason','reason_code','error_type','diagnostic','diagnostics'] if k in packet}
            matched=(packet.get('cpt_sha256')==safe.get('cpt_sha256') and
                     packet.get('artifact_role')==safe.get('artifact_role'))
            safe['receipt_binding']='matched' if matched else 'missing_or_mismatched'
            # Never expose arbitrary broker strings, even if they look like codes.
            if matched:
                diagnostic=packet.get('diagnostic')
                if isinstance(diagnostic,dict) and diagnostic.get('category') in _BROKER_CATEGORIES:
                    safe['broker_category']=diagnostic['category']
                    code=_safe_upstream_code(diagnostic.get('upstream_code'))
                    if code is not None:safe['upstream_code']=code
                reason=str(packet.get('reason','')).casefold()
                if 'physical resource is not registered' in reason:
                    safe['broker_reason_code']='unregistered_physical_resource'
                elif 'connection mapping' in reason:
                    safe['broker_reason_code']='unverified_connection_mapping'
                elif 'read-only' in reason or 'readonly' in reason:
                    safe['broker_reason_code']='readonly_policy_rejection'
                else:safe['broker_reason_code']=safe.get('broker_category','broker_rejected_request')
        except (ValueError,TypeError,KeyError,OSError):
            safe['receipt_binding']='unreadable'
    artifact=output/'failure-diagnostic.json'
    write(artifact,private)
    safe.update(diagnostic_artifact=artifact.name,diagnostic_sha256=digest(artifact))
    return safe

def _reference_denominator(reference, *, reference_sha, context, views, max_rows, reason,
                           reference_after=None):
    """Certify reference schema only; unavailable comparisons earn no score.

    A repeated reference with a different valid schema invalidates that view's
    denominator. Changed values alone do not erase the observed field contract.
    """
    result = {'metric_version': 'field-accuracy-v1', 'state': 'not_comparable',
              'field_accuracy': None, 'observed_field_accuracy': None,
              'expected_fields': 0, 'known_expected_fields': 0, 'evaluated_fields': 0,
              'correct_fields': 0, 'expected_field_denominator_complete': False,
              'evaluation_coverage': None, 'views': [], 'reason': reason,
              'denominator_scope': 'validated reference schema only; no candidate correctness evidence'}
    def bound(packet, role):
        return (isinstance(packet, dict) and packet.get('cpt_sha256') == reference_sha and
                packet.get('context') == context and packet.get('artifact_role', role) == role and
                type(packet.get('complete')) is bool and type(packet.get('truncated')) is bool and
                packet['complete'] != packet['truncated'] and
                isinstance(packet.get('views'), dict))
    def schema(table, packet):
        if not isinstance(table, dict) or not isinstance(table.get('columns'), list) or not isinstance(table.get('rows'), list):
            raise ValueError('Invalid reference table')
        # A broker's max_rows+1 sentinel proves values are incomplete, while
        # its independently bound typed output schema can still be known.
        limit = max_rows + 1 if packet['complete'] is False and packet['truncated'] is True else max_rows
        return _table(table, limit)[0]
    try:
        if (type(max_rows) is not int or max_rows < 1 or not isinstance(context, dict) or
                not {'target_id', 'data_version', 'parameters'} <= context.keys() or
                not context['target_id'] or not context['data_version'] or not views):
            return result
        ids = [view['id'] for view in views]
        if any(not isinstance(key, str) or not key for key in ids) or len(set(ids)) != len(ids):
            return result
        valid = bound(reference, 'reference')
        for key in ids:
            view = {'id': key, 'fields': [], 'comparison_scope': 'unavailable', 'reason': reason}
            result['views'].append(view)
            try:
                if not valid: raise ValueError('Reference receipt unavailable or unbound')
                columns = schema(reference['views'][key], reference)
                if bound(reference_after, 'reference_after'):
                    if schema(reference_after['views'][key], reference_after) != columns:
                        raise ValueError('Repeated reference schema changed')
                view.update(expected_fields=len(columns), denominator_verified=True,
                            denominator_basis='bound_complete_reference' if reference['complete'] else 'bound_schema_only_incomplete_values',
                            fields=[{'name': name, 'reference_type': kind, 'state': 'not_comparable',
                                     'reason': reason} for name, kind in columns])
                result['known_expected_fields'] += len(columns)
            except (ValueError, TypeError, KeyError, AttributeError):
                view.update(denominator_verified=False, reason='reference_schema_unavailable_or_inconsistent')
        result['expected_fields'] = result['known_expected_fields']
        result['expected_field_denominator_complete'] = all(v['denominator_verified'] for v in result['views'])
        result['unknown_denominator_view_ids'] = [v['id'] for v in result['views'] if not v['denominator_verified']]
        if result['expected_field_denominator_complete'] and result['expected_fields']:
            result['evaluation_coverage'] = 0.0
    except (ValueError, TypeError, KeyError, AttributeError):
        pass
    return result


def _validate_reference_schema_evidence(job):
    """Only administrator-pinned pointers, never discretionary columns."""
    if 'reference_schema_evidence' not in job:
        return
    mapping = job['reference_schema_evidence']
    views = job.get('views')
    if not isinstance(mapping, dict) or not isinstance(views, list) or not views:
        raise ValueError('Conditional schema evidence requires a mapping and known views')
    ids = [view.get('id') if isinstance(view, dict) else None for view in views]
    if (any(not isinstance(key, str) or not key for key in ids) or len(set(ids)) != len(ids)
            or any(key not in ids for key in mapping)):
        raise ValueError('Conditional schema evidence must name unique known views')
    for record in mapping.values():
        if (not isinstance(record, dict) or set(record) != {'file', 'sha256'}
                or not isinstance(record['file'], str) or not Path(record['file']).is_absolute()
                or not isinstance(record['sha256'], str)
                or not re.fullmatch(r'[0-9a-fA-F]{64}', record['sha256'])):
            raise ValueError('Pinned absolute conditional schema evidence pointer required')


def _retain_reference_denominator(result, receipts, job, reference_sha, output, reason,
                                  *, reference_cpt=None):
    fields = _reference_denominator(receipts.get('reference'), reference_sha=reference_sha,
        context=job['context'], views=job['views'], max_rows=job['max_rows'], reason=reason,
        reference_after=receipts.get('reference_after'))
    mapping = job.get('reference_schema_evidence', {})
    if mapping and reference_cpt is not None and digest(reference_cpt) == reference_sha:
        from .conditional_native_schema import verify_schema_evidence
        specs = {view['id']: view for view in job['views']}
        for view in fields['views']:
            if view.get('denominator_verified') or view['id'] not in mapping:
                continue
            try:
                spec = specs[view['id']]
                proof = verify_schema_evidence(mapping[view['id']], reference_cpt=reference_cpt,
                    reference_sha=reference_sha, dataset=spec.get('reference_dataset', spec['id']),
                    parameters=job['context']['parameters'])
                columns = proof['columns']
                if (proof.get('policy') != 'conditional_native_schema_v1'
                        or proof.get('denominator_basis') != 'conditional_authored_interface'
                        or any(proof.get(flag) is not False for flag in
                               ('execution_verified', 'values_available', 'comparison_authorized'))
                        or not isinstance(columns, list) or not 1 <= len(columns) <= 5000
                        or any(not isinstance(column, dict) or not isinstance(column.get('name'), str)
                               or not column['name'] or column.get('type') not in
                               {'text', 'integer', 'decimal', 'boolean', 'binary', 'date', 'datetime'}
                               or not isinstance(column.get('physical_type'), str) or not column['physical_type']
                               for column in columns)
                        or len({column['name'].casefold() for column in columns}) != len(columns)):
                    raise ValueError('Invalid conditional authored interface')
                view.update(expected_fields=len(columns), denominator_verified=True,
                    denominator_basis='conditional_authored_interface', execution_verified=False,
                    values_available=False, comparison_authorized=False,
                    schema_evidence_sha256=mapping[view['id']]['sha256'],
                    fields=[{'name': column['name'], 'reference_type': column['type'],
                             'physical_type': column['physical_type'], 'state': 'not_comparable',
                             'reason': reason} for column in columns])
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                view['conditional_schema_evidence_state'] = 'unavailable'
        fields['known_expected_fields'] = sum(view.get('expected_fields', 0)
            for view in fields['views'] if view.get('denominator_verified'))
        fields['expected_fields'] = fields['known_expected_fields']
        fields['expected_field_denominator_complete'] = bool(fields['views']) and all(
            view.get('denominator_verified') for view in fields['views'])
        fields['unknown_denominator_view_ids'] = [view['id'] for view in fields['views']
            if not view.get('denominator_verified')]
        fields['evaluation_coverage'] = (0.0 if fields['expected_field_denominator_complete']
            and fields['expected_fields'] else None)
    result.update(field_metrics=fields, field_accuracy=None)
    write(output / 'field-metrics.json', fields)


def _execute_views_independently(job, candidate, reference, output, *, execute=True):
    """One transport/permission failure must not erase other view measurements."""
    views=job['views'];ids=[v['id'] for v in views]
    if len(set(ids))!=len(ids) or any(not isinstance(v,str) or not v for v in ids):
        raise ValueError('Unique view IDs required')
    records=[]
    for i,spec in enumerate(views):
        child={**job,'candidate_cpt':str(candidate),'reference_cpt':str(reference),'views':[spec]}
        if 'reference_schema_evidence' in job:
            child['reference_schema_evidence'] = {key: value for key, value in job['reference_schema_evidence'].items()
                if key == spec['id']}
        path=output/('view-'+str(i)+'-job.json');write(path,child)
        record=run_job(path,output/('view-'+str(i)),execute=execute)
        record['view_id']=spec['id'];records.append(record)
    from .comparison_metadata import aggregate_comparison_metadata
    metadata=aggregate_comparison_metadata({**job,'candidate_sha256':digest(candidate),
        'reference_sha256':digest(reference)},candidate,reference,records)
    metrics=[r['field_metrics'] for r in records if r.get('field_metrics')]
    expected=sum(m.get('known_expected_fields', m.get('expected_fields')) or 0 for m in metrics)
    evaluated=sum(m['evaluated_fields'] for m in metrics)
    correct=sum(m['correct_fields'] for m in metrics)
    complete=len(metrics)==len(records) and all(m.get('expected_field_denominator_complete') and
        (m['field_accuracy'] is not None or m.get('reference_scope')=='candidate_only' and m['expected_fields']==0) for m in metrics)
    denominator_complete=len(metrics)==len(records) and all(m.get('expected_field_denominator_complete') for m in metrics)
    fields={'metric_version':'field-accuracy-v1','expected_fields':expected if denominator_complete else None,
            'known_expected_fields':expected,'unknown_denominator_view_ids':[r['view_id'] for r in records
                if not r.get('field_metrics',{}).get('expected_field_denominator_complete')],
            'evaluated_fields':evaluated,
            'correct_fields':correct,'expected_field_denominator_complete':len(metrics)==len(records) and all(m.get('expected_field_denominator_complete') for m in metrics),
            'field_accuracy':100*correct/expected if complete and expected else None,
            'observed_field_accuracy':100*correct/evaluated if evaluated else None,
            'evaluation_coverage':evaluated/expected if expected and denominator_complete else None,
            'views':[v for m in metrics for v in m['views']],
            'unavailable_view_ids':metadata['unavailable_view_ids'],
            'candidate_only_view_ids':metadata['candidate_only_view_ids']}
    write(output/'field-metrics.json',fields)
    return {'state':metadata['state'],'score':metadata['score'],
            'field_accuracy':fields['field_accuracy'],'field_metrics':fields,'view_results':records,
            'view_evaluation_coverage':metadata['view_evaluation_coverage'],
            'applicable_view_ids':metadata['applicable_view_ids'],
            'executor_called':any(r['executor_called'] for r in records)}


def run_job(job_path, output, *, execute=False, generate=False, allow_model_input=False):
    job_path=Path(job_path).resolve();output=Path(output).resolve()
    # Never overwrite prior scores, receipts, or feedback.
    output.mkdir(parents=True,exist_ok=False,mode=0o700)
    result={'case_id':None,'state':'not_run','score':None,'field_accuracy':None,'model_called':False,
            'executor_called':False,'human_approved':False,'sql_similarity_used':False}
    result['evaluator_code_sha256']={name:digest(Path(__file__).with_name(name))
                                     for name in ['result_job.py','result_equivalence.py','field_accuracy.py','artifact_registry.py','view_scope.py']}
    started=time.monotonic()
    stage='job_validation'
    request=response=None
    receipts = {}; job = {}; reference_sha = None; reference = None
    try:
        job=read(job_path)
        resolve=lambda name:(job_path.parent/job[name]).resolve()
        if not isinstance(job['case_id'],str) or not job['case_id']:raise ValueError('Missing case ID')
        result['case_id']=job['case_id']
        _validate_reference_schema_evidence(job)
        frozen=None
        if 'frozen_reference_results' in job:
            frozen_path=resolve('frozen_reference_results')
            if digest(frozen_path)!=job.get('frozen_reference_sha256'):
                raise ValueError('Frozen reference artifact changed or missing fingerprint')
            frozen=read(frozen_path)
        if generate:
            stage='generation'
            if not allow_model_input:raise ValueError('Explicit model-input authorization flag required')
            from report_agent.migration.generation_job import generate_report
            generation_path=resolve('generation_job');g=read(generation_path)
            # Fix source/evidence/config paths before moving the job into a new run.
            for key in ['source_cpt','evidence_index','codex_home','source_contracts_file',
                        'human_guides_file','feedback_resolution_file','requirements_file']:
                if key in g:g[key]=str((generation_path.parent/g[key]).resolve())
            if isinstance(g.get('evidence_feedback'),dict):
                feedback=dict(g['evidence_feedback'])
                for key in ['inventory_file','transport_config']:
                    if isinstance(feedback.get(key),str) and feedback[key]:
                        feedback[key]=str((generation_path.parent/feedback[key]).resolve())
                g['evidence_feedback']=feedback
            prompt=Path(__file__).parents[1]/'prompts/benchmark_migration.txt'
            requirements=prompt.read_text(encoding='utf8')
            if g.get('requirements_file'):requirements+='\n'+Path(g['requirements_file']).read_text(encoding='utf8')
            task=output/'requirements.txt';task.write_text(requirements,encoding='utf8')
            g['requirements_file']=str(task);g['output']=str(output/'generation')
            actual=output/'generation-job.json';write(actual,g)
            # Preflight does not consume tokens; --execute is separate from generation.
            generate_report(actual,live=False)
            result['model_called']=True
            generated=generate_report(actual,live=True)
            delivery=generated.get('candidate_file') or generated.get('delivery_file')
            if not delivery:raise RuntimeError('Generation did not deliver a CPT')
            candidate=Path(delivery)
            result['generation']={k:generated.get(k) for k in ['generation_tokens','preparation_tokens','usage_complete','input_hash','candidate_generated','report_delivered','delivery_state','pending_dataset_ids']}
            result['fixed_prompt_sha256']=digest(prompt)
        else:candidate=resolve('candidate_cpt')
        reference=resolve('reference_cpt')
        stage='artifact_validation'
        # Parsing only. No CPT embedded code/SQL is executed by this module.
        candidate_sha=parse_cpt(candidate).sha256;reference_sha=parse_cpt(reference).sha256
        if job.get('reference_sha256') and job['reference_sha256']!=reference_sha:raise ValueError('Reference CPT changed')
        if job.get('candidate_sha256') and job['candidate_sha256']!=candidate_sha:raise ValueError('Candidate CPT changed')
        # Null mappings alone never certify absence. Explicit extra scope is
        # bound to actual frozen inventories and never receives a numeric score.
        if any(v.get('reference_scope')=='candidate_only' for v in job['views']) and not job.get('reference_sha256'):
            raise ValueError('Frozen reference SHA required for candidate-only scope')
        scopes=[candidate_only_scope(v,reference_cpt=reference,reference_sha256=job.get('reference_sha256'),
                    candidate_cpt=candidate,candidate_sha256=candidate_sha)
                if v.get('reference_scope') not in {'reference_only','missing_reference_fields'} else None for v in job['views']]
        missing_scopes=[reference_only_scope(v,reference_cpt=reference,reference_sha256=job.get('reference_sha256'),
                    candidate_cpt=candidate,candidate_sha256=candidate_sha) for v in job['views']]
        missing_scope=missing_scopes[0] if len(missing_scopes)==1 else None
        field_absence_requested=any(v.get('reference_scope')=='missing_reference_fields' for v in job['views'])
        if (any(missing_scopes) or field_absence_requested) and not execute:
            raise ValueError('Missing reference scope requires fresh reference brackets')
        if len(scopes)==1 and scopes[0] is not None:
            if digest(candidate)!=candidate_sha or digest(reference)!=reference_sha:
                raise ValueError('CPT changed during scope certification')
            fields=scope_field_metrics(scopes[0])
            result.update(state='not_applicable',reference_scope='candidate_only',scope_discrepancy=scopes[0],
                field_metrics=fields,field_accuracy=None,score=None,candidate_sha256=candidate_sha,
                reference_sha256=reference_sha,job_sha256=digest(job_path),context=job['context'],
                latency_seconds=round(time.monotonic()-started,6),
                score_scope='Extra candidate scope retained; no reference fields or correctness assertion')
            write(output/'field-metrics.json',fields)
            attach_primary_field_score(result)
            write(output/'result.json',result)
            return result
        if (execute or any(scopes)) and len(job['views'])>1:
            if not execute:
                job={**job,**{key:str(resolve(key)) for key in ['reference_results','candidate_results']}}
            stage='independent_view_execution'
            result.update(_execute_views_independently(job,candidate,reference,output) if execute else
                          _execute_views_independently(job,candidate,reference,output,execute=False))
            result.update(candidate_sha256=candidate_sha,reference_sha256=reference_sha,job_sha256=digest(job_path),context=job['context'])
            if digest(candidate)!=candidate_sha or digest(reference)!=reference_sha:raise ValueError('CPT changed during evaluation')
            result['latency_seconds']=round(time.monotonic()-started,6)
            result['score_scope']='Independent per-view execution; unavailable views retain a null score'
            attach_primary_field_score(result)
            write(output/'result.json',result)
            return result
        receipts={}
        if execute:
            command=job['executor_command']
            if not isinstance(command,list) or not command or any(not isinstance(v,str) or not v for v in command):raise ValueError('Executor must be a trusted argument list, never shell text')
            timeout=job.get('executor_timeout_seconds',60)
            if type(timeout) is not int or not 1<=timeout<=600:raise ValueError('Invalid execution timeout')
            for role,cpt,sha in [('reference',reference,reference_sha),('candidate',candidate,candidate_sha),('reference_after',reference,reference_sha)]:
                if role=='candidate' and missing_scope is not None:
                    # Absence is an artifact fact, not a fabricated empty SQL
                    # relation or a claim that any company query was executed.
                    receipts[role]={'cpt_sha256':candidate_sha,'context':job['context'],
                        'complete':True,'truncated':False,'views':{},'artifact_role':'candidate',
                        'scope_absence_certification':missing_scope,'query_executed':False}
                    write(output/'candidate-receipt.json',receipts[role])
                    continue
                stage=role+'_execution'
                request=output/(role+'-request.json');response=output/(role+'-receipt.json')
                write(request,{'schema_version':1,'cpt':str(cpt),'cpt_sha256':sha,
                               'artifact_role':role,
                               **({'reference_cpt':str(reference)} if field_absence_requested else {}),
                               'context':job['context'],'views':job['views'],'max_rows':job['max_rows'],
                               'policy':'permanent_readonly_complete_results_no_cpt_scripts'})
                result['executor_called']=True
                # Trusted administrator-configured broker. No model-written program.
                with (output/(role+'-executor.log')).open('wb') as log:
                    subprocess.run(command+['--request',str(request),'--output',str(response)],
                                   stdin=subprocess.DEVNULL,stdout=log,stderr=log,timeout=timeout,check=True,shell=False)
                stage=role+'_receipt_validation'
                receipts[role]=read(response)
                packet=receipts[role]
                if (not isinstance(packet,dict) or packet.get('cpt_sha256')!=sha
                        or packet.get('context')!=job['context'] or not isinstance(packet.get('views'),dict)
                        or type(packet.get('complete')) is not bool or type(packet.get('truncated')) is not bool
                        or packet.get('artifact_role',role)!=role):
                    raise ValueError('Invalid or incomplete executor receipt')
                if role=='candidate' and field_absence_requested:
                    absence=packet.get('scope_absence_certification',{})
                    if (absence.get('candidate_field_absence_verified') is not True or
                            absence.get('all_candidate_query_contracts_verified') is not True or
                            absence.get('candidate_cpt_sha256')!=candidate_sha or
                            absence.get('reference_cpt_sha256')!=reference_sha or packet['views']!={}):
                        raise ValueError('Candidate complete output field absence was not verified')
                    missing_scope=absence
            stage='reference_stability_validation'
            native_provisional=any(
                record.get('scratch_reference_replay',{}).get('native_reference_provisional') is True
                for record in receipts['reference'].get('execution_provenance',{}).values())
            if native_provisional:
                from .native_reference import finalize_native_reference_bracket
                stage='native_reference_certification'
                before,after,certificate=finalize_native_reference_bracket(
                    receipts['reference'],receipts['candidate'],receipts['reference_after'],
                    reference_sha=reference_sha,candidate_sha=candidate_sha,
                    context=job['context'],views=job['views'],max_rows=job['max_rows'])
                # Original broker receipts stay immutable. Only the evaluator's
                # independently derived, bracket-bound copies authorize scoring.
                write(output/'native-reference-certification.json',certificate)
                receipts['reference']=before;receipts['reference_after']=after
                write(output/'reference-certified-receipt.json',before)
                write(output/'reference_after-certified-receipt.json',after)
                stage='reference_stability_validation'
            stability=compare_receipts(receipts['reference'],receipts['reference_after'],
                reference_sha=reference_sha,candidate_sha=reference_sha,context=job['context'],
                views=[{**view,'allow_empty':True,'empty_reason':'reference self-comparison checks stability only'}
                       for view in job['views']],max_rows=job['max_rows'])
            stability['verification_scope']='reference repeatability only; not candidate correctness or business approval'
            write(output/'reference-stability.json',stability)
            if stability.get('score') != 100:
                if digest(candidate)!=candidate_sha or digest(reference)!=reference_sha:
                    raise ValueError('CPT changed during evaluation')
                result.update(state='not_comparable',score=None,reason='Reference bracket unstable or incomplete',
                              reference_stability_verified=False, candidate_sha256=candidate_sha,
                              reference_sha256=reference_sha, job_sha256=digest(job_path), context=job['context'],
                              latency_seconds=round(time.monotonic()-started,6))
                _retain_reference_denominator(result, receipts, job, reference_sha, output,
                                               'reference_bracket_unstable_or_incomplete', reference_cpt=reference)
                attach_primary_field_score(result)
                write(output/'result.json',result)
                return result
            result['reference_stability_verified']=True
            result['mode']='trusted_executor'
        else:
            for role in ['reference','candidate']:
                receipts[role]=read(resolve(role+'_results'))
                packet=receipts[role]
                if ('native_comparison_certification' in packet or any(
                        item.get('scratch_reference_replay',{}).get('native_reference_provisional') is True
                        for item in packet.get('execution_provenance',{}).values())):
                    raise ValueError('Native reference scoring requires freshly executed evaluator brackets')
                write(output/(role+'-receipt.json'),receipts[role])
            result['mode']='imported_results'
        if digest(candidate)!=candidate_sha or digest(reference)!=reference_sha:raise ValueError('CPT changed during evaluation')
        stage='comparison'
        if frozen is not None:
            frozen_check=check_frozen_reference(frozen,receipts,reference_sha=reference_sha,
                context=job['context'],views=job['views'],max_rows=job['max_rows'])
            write(output/'frozen-reference-check.json',frozen_check)
            result['frozen_reference_verified']=frozen_check['passed']
            if not frozen_check['passed']:
                result.update(state='not_comparable',score=None,field_accuracy=None,
                    reason=frozen_check['reason'],reference_sha256=reference_sha,
                    candidate_sha256=candidate_sha,job_sha256=digest(job_path),context=job['context'])
                attach_primary_field_score(result)
                write(output/'result.json',result)
                return result
        comparison_views=job['views']
        if missing_scope is not None:
            comparison_views=[{**view,'allow_empty':True,
                'empty_reason':'Verified absent dataset measures missing field interface, not empty value correctness'}
                for view in comparison_views]
            result['scope_discrepancy']=missing_scope
        fields=compare_fields(receipts['reference'],receipts['candidate'],reference_sha=reference_sha,
                              candidate_sha=candidate_sha,context=job['context'],views=comparison_views,max_rows=job['max_rows'])
        result.update(field_metrics=fields,field_accuracy=fields['field_accuracy'])
        if not fields.get('expected_field_denominator_complete') and not fields.get('expected_fields'):
            _retain_reference_denominator(result, receipts, job, reference_sha, output,
                                           'comparison_unavailable', reference_cpt=reference)
        else:
            write(output/'field-metrics.json',fields)
        comparison=compare_receipts(receipts['reference'],receipts['candidate'],reference_sha=reference_sha,
                                    candidate_sha=candidate_sha,context=job['context'],views=job['views'],max_rows=job['max_rows'])
        result.update(comparison,candidate_sha256=candidate_sha,reference_sha256=reference_sha,
                      job_sha256=digest(job_path),context=job['context'],
                      receipt_sha256={role:digest(output/(role+'-receipt.json')) for role in receipts})
    except Exception as error:
        # Avoid printing connection strings, business rows or model/driver errors.
        result.update(state='execution_failed',score=None,field_accuracy=None,error_type=type(error).__name__,failure_stage=stage,
                      attribution='unresolved_framework_or_environment' if stage!='comparison' else 'measurement_contract_failure')
        result['failure']=_failure_diagnostic(output,stage,error,request,response)
        previous_fields = result.pop('field_metrics', None)
        try:
            if previous_fields is not None:
                _retain_reference_denominator(result, {}, job, reference_sha, output,
                                               'measurement_invalidated:' + stage, reference_cpt=reference)
            if ((receipts.get('reference') or job.get('reference_schema_evidence'))
                    and reference_sha and reference and digest(reference) == reference_sha):
                _retain_reference_denominator(result, receipts, job, reference_sha, output,
                                               'comparison_not_completed:' + stage, reference_cpt=reference)
        except (OSError, ValueError, TypeError, KeyError):
            pass
    result['latency_seconds']=round(time.monotonic()-started,6)
    result['score_scope']='Exact typed data equality on declared views/scenarios; not layout certification or human approval'
    attach_primary_field_score(result)
    write(output/'result.json',result)
    return result
