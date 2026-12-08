"""Offline typed-value evaluation of frozen requirements-report snapshots.

Reference artifacts are evaluator inputs only. This module has no generator,
executor, credentials, network calls, or SQL-similarity metric.
"""
from .field_accuracy import compare_fields
from .result_equivalence import compare_receipts


def _receipt(snapshot, identity, context):
    if not isinstance(snapshot, dict):
        raise ValueError('Snapshot must be an object')
    # The legacy comparison helper calls its artifact binding cpt_sha256. Here it
    # is an internal adapter label, never a claim that a CPT was used.
    return {'cpt_sha256':identity, 'context':context,
            'complete':snapshot.get('complete'), 'truncated':snapshot.get('truncated'),
            'comparison_authorized':snapshot.get('comparison_authorized',True),
            'views':{'report':{'columns':snapshot.get('columns'), 'rows':snapshot.get('rows')}}}


def evaluate_requirement_cases(cases):
    """Score inline frozen snapshots without querying or generating anything.

    Snapshot IDs identify the same frozen source data version, rather than the
    content hash of each result (different results should still be comparable).
    Column multisets diagnose fields; whole-row multisets check association.
    """
    if not isinstance(cases,list) or not cases:
        raise ValueError('Nonempty case list required')
    seen=set(); records=[]; input_tokens=0; output_tokens=0; usage_cases=0
    for case in cases:
        if not isinstance(case,dict):
            raise ValueError('Case must be an object')
        case_id=case.get('case_id')
        if not isinstance(case_id,str) or not case_id.strip() or case_id in seen:
            raise ValueError('Unique nonempty case_id required')
        seen.add(case_id)
        usage=case.get('usage')
        if usage is not None:
            if not isinstance(usage,dict) or any(type(usage.get(key)) is not int or usage[key]<0 for key in ('input_tokens','output_tokens')):
                raise ValueError('Usage requires nonnegative integer token counts')
            input_tokens+=usage['input_tokens'];output_tokens+=usage['output_tokens'];usage_cases+=1
        record={'case_id':case_id,'state':'not_comparable','reason':None,
                'field_accuracy':None,'whole_row':None,'usage':usage,
                'reference_snapshot_id':case.get('reference_snapshot_id'),
                'candidate_snapshot_id':case.get('candidate_snapshot_id')}
        records.append(record)
        reference=case.get('reference');candidate=case.get('candidate')
        if reference is None:
            record.update(state='missing_reference',reason='No reference measurement supplied')
            continue
        if candidate is None:
            record.update(state='missing_candidate',reason='No candidate measurement supplied')
            continue
        if not isinstance(reference,dict) or not isinstance(candidate,dict):
            record.update(state='invalid_snapshot',reason='Snapshot must be an object')
            continue
        rid=case.get('reference_snapshot_id');cid=case.get('candidate_snapshot_id')
        if not isinstance(rid,str) or not rid.strip() or not isinstance(cid,str) or not cid.strip() or rid!=cid:
            record['reason']='snapshot_identity_mismatch_or_missing'
            continue
        # Do not erase differing explicit execution identities by adapting them.
        identity_keys=('source_id','parameters_sha256','context')
        if any(reference.get(key)!=candidate.get(key) for key in identity_keys):
            record['reason']='execution_context_mismatch'
            continue
        context={'target_id':'offline:'+case_id,'data_version':rid,'parameters':reference.get('parameters_sha256')}
        try:
            a=_receipt(reference,'reference',context);b=_receipt(candidate,'candidate',context)
            options=dict(reference_sha='reference',candidate_sha='candidate',context=context,views=[{'id':'report'}],max_rows=5000)
            whole=compare_receipts(a,b,**options)
            fields=compare_fields(a,b,**options)
            record.update(state=whole['state'],whole_row=whole,field_accuracy=fields,
                          reason=whole.get('reason'))
        except (ValueError,TypeError,KeyError,AttributeError) as error:
            record.update(state='invalid_snapshot',reason=str(error))
    measured=[r for r in records if r['whole_row'] is not None and r['whole_row']['score'] is not None]
    field_measured=[r for r in records if r['field_accuracy'] is not None and r['field_accuracy']['field_accuracy'] is not None]
    observed=[r['field_accuracy']['observed_field_accuracy'] for r in records if r['field_accuracy'] is not None and r['field_accuracy']['observed_field_accuracy'] is not None]
    n=len(records)
    return {'schema_version':1,'cases':records,'scheduled_cases':n,'measured_cases':len(measured),
            'evaluation_coverage':len(measured)/n,'field_measured_cases':len(field_measured),
            'field_evaluation_coverage':len(field_measured)/n,
            'missing_candidate_cases':sum(r['state']=='missing_candidate' for r in records),
            'missing_reference_cases':sum(r['state']=='missing_reference' for r in records),
            'failed_cases':sum(r['state']=='failed' for r in records),
            'unmeasured_cases':n-len(measured),
            'full_suite_pass_rate':sum(r['state']=='passed' for r in records)/n,
            'mean_field_accuracy':sum(r['field_accuracy']['field_accuracy'] for r in field_measured)/n if len(field_measured)==n else None,
            'mean_observed_field_accuracy':sum(observed)/len(observed) if observed else None,
            'usage':{'measured_cases':usage_cases,'coverage':usage_cases/n,
                     'observed_input_tokens':input_tokens,'observed_output_tokens':output_tokens,
                     'input_tokens':input_tokens if usage_cases==n else None,
                     'output_tokens':output_tokens if usage_cases==n else None,
                     'total_tokens':input_tokens+output_tokens if usage_cases==n else None},
            'sql_similarity_used':False,'human_approved':False,'enterprise_pilot_accepted':False}
