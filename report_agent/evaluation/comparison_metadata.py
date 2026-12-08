"""Aggregate applicability metadata without changing measured reference fields."""
import hashlib
import json
from pathlib import Path
from .view_scope import candidate_only_scope, scope_field_metrics


def recertify_candidate_only(job, candidate, reference, records):
    """Recompute extra-scope certificates from exact original CPT inventories."""
    specs={v['id']:v for v in job['views']}
    if (len(specs)!=len(job['views']) or [r.get('view_id') for r in records]!=[v['id'] for v in job['views']]):
        raise ValueError('Complete unique comparison view contracts required')
    certificates={}
    for record in records:
        vid=record.get('view_id')
        if vid not in specs:raise ValueError('Comparison result view is not registered')
        spec=specs[vid]
        if spec.get('reference_scope')!='candidate_only':continue
        certificate=candidate_only_scope(spec,reference_cpt=reference,
            reference_sha256=job['reference_sha256'],candidate_cpt=candidate,
            candidate_sha256=job['candidate_sha256'])
        if (record.get('state')=='not_applicable' and record.get('reference_scope')=='candidate_only'
                and record.get('scope_discrepancy')==certificate
                and record.get('field_metrics')==scope_field_metrics(certificate)
                and record.get('candidate_sha256')==job['candidate_sha256']
                and record.get('reference_sha256')==job['reference_sha256']
                and record.get('context')==job['context']
                and record.get('score') is None and record.get('field_accuracy') is None):
            certificates[vid]=certificate
    return certificates


def aggregate_comparison_metadata(job,candidate,reference,records):
    """Exclude only freshly recertified, exact zero-reference extra scopes."""
    certificates=recertify_candidate_only(job,candidate,reference,records)
    excluded=[r['view_id'] for r in records if r.get('view_id') in certificates]
    applicable=[r for r in records if r.get('view_id') not in certificates]
    scored=[r for r in applicable if r.get('score') is not None and r.get('state') in {'passed','failed'}]
    if not applicable:state='not_applicable';score=None;coverage=None
    elif len(scored)!=len(applicable):state='not_comparable';score=None;coverage=len(scored)/len(applicable)
    else:
        state='passed' if all(r['score']==100 for r in applicable) else 'failed'
        score=sum(r['score'] for r in applicable)/len(applicable);coverage=1.0
    return {'state':state,'score':score,'view_evaluation_coverage':coverage,
        'applicable_view_ids':[r['view_id'] for r in applicable],
        'candidate_only_view_ids':excluded,
        'unavailable_view_ids':[r['view_id'] for r in applicable if r.get('field_accuracy') is None]}


def _read_pin(path,expected):
    raw=Path(path).read_bytes()
    if len(raw)>64*1024*1024 or hashlib.sha256(raw).hexdigest()!=expected:
        raise ValueError('Pinned comparison metadata input changed')
    return json.loads(raw)


def write_metadata_overlay(job_file,output):
    """Pure-file recertification, never a new score measurement or authorization."""
    path=Path(job_file).resolve();config=json.loads(path.read_text(encoding='utf8'))
    if (type(config)is not dict or set(config)!={'schema_version','result_file','result_sha256',
            'evaluation_job_file','evaluation_job_sha256'} or type(config['schema_version'])is not int
            or config['schema_version']!=1):
        raise ValueError('Exact pinned comparison metadata job required')
    result_path=(path.parent/config['result_file']).resolve();evaluation_path=(path.parent/config['evaluation_job_file']).resolve()
    result=_read_pin(result_path,config['result_sha256']);job=_read_pin(evaluation_path,config['evaluation_job_sha256'])
    if (result.get('job_sha256')!=config['evaluation_job_sha256']
            or result.get('candidate_sha256')!=job['candidate_sha256']
            or result.get('reference_sha256')!=job['reference_sha256']
            or result.get('context')!=job['context'] or result.get('case_id')!=job['case_id']):
        raise ValueError('Comparison result differs from pinned evaluation job')
    records=result.get('view_results')
    if records is None and len(job['views'])==1:
        records=[{**result,'view_id':job['views'][0]['id']}]
    if (not isinstance(records,list) or [r.get('view_id') for r in records]!=[v['id'] for v in job['views']]):
        raise ValueError('Exact complete comparison view inventory required')
    candidate=(evaluation_path.parent/job['candidate_cpt']).resolve();reference=(evaluation_path.parent/job['reference_cpt']).resolve()
    # Pin both CPTs even when a case contains no candidate-only view.
    for file,key in [(candidate,'candidate_sha256'),(reference,'reference_sha256')]:
        if hashlib.sha256(file.read_bytes()).hexdigest()!=job[key]:raise ValueError('Frozen CPT changed')
    certs=recertify_candidate_only(job,candidate,reference,records)
    if any(v.get('reference_scope')=='candidate_only' and v['id'] not in certs for v in job['views']):
        raise ValueError('Candidate-only result differs from recertified exact zero-reference scope')
    metadata=aggregate_comparison_metadata(job,candidate,reference,records)
    preserved={key:result.get(key) for key in ['field_metrics','field_score','field_accuracy','primary_metric','primary_score']}
    value={'policy':'recertified_comparison_applicability_metadata_v1',
        'metadata_job_file':str(path),'metadata_job_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
        'implementation_sha256':{name:hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
            for name in ['comparison_metadata.py','view_scope.py']},
        'source_result_file':str(result_path),'source_result_sha256':config['result_sha256'],
        'evaluation_job_file':str(evaluation_path),'evaluation_job_sha256':config['evaluation_job_sha256'],
        'original_metadata':{key:result.get(key) for key in ['state','score','view_evaluation_coverage']},
        'recomputed_metadata':metadata,'recertified_candidate_only_scopes':certs,
        'unchanged_reference_field_measurements':preserved,'query_executed':False,'model_called':False,
        'new_score_measurement':False,'comparison_authorization_issued':False,'human_approved':False}
    destination=Path(output)
    with destination.open('x',encoding='utf8') as stream:json.dump(value,stream,ensure_ascii=False,indent=2);stream.write('\n')
    return value
