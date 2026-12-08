"""Evaluator-derived native reference evidence and observed bracket certification.

Authorization is computed after real candidate execution. Static job/model flags
cannot opt into it. Historical deployment equivalence and cross-table atomicity
remain separate limitations, just as observed direct-reference repeatability is
not a transactionally frozen company database.
"""
from collections import Counter
from copy import deepcopy
from datetime import datetime
import hashlib
import json
from pathlib import Path

from .result_equivalence import _table
from .scratch_snapshots import compile_snapshot
from .native_batch_compile import compile_native_bound_batch
from .scratch_control_runtime import _context, _session_options
from report_agent.ingestion.cpt import parse_cpt
from report_agent.ingestion.finereport_xml import parse_finereport_xml


def _json(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()


def _sha(value):
    return hashlib.sha256(value).hexdigest()


def _read(path, digest):
    path=Path(path)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError('Pinned private regular native evidence file required')
    raw=path.read_bytes()
    if _sha(raw)!=digest:
        raise ValueError('Native certification evidence fingerprint mismatch')
    return raw


def _time(value):
    result=datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError('Observed UTC-aware execution timestamps required')
    return result


def verify_native_attempt(job,native,evidence):
    """Recompute execution pins and complete typed input signatures from files."""
    source=parse_cpt(Path(job['source_cpt']))
    if source.sha256!=job['source_sha256']:
        raise ValueError('Native source CPT changed')
    datasets=[d for d in source.datasets if d.name==job['dataset'] and d.kind=='sql']
    if len(datasets)!=1:
        raise ValueError('Exactly one native source dataset required')
    raw_cpt=_read(job['source_cpt'],job['source_sha256'])
    raw_nodes=[node for node in parse_finereport_xml(raw_cpt).findall('./TableDataMap/TableData') if node.get('name')==job['dataset']]
    if len(raw_nodes)!=1:
        raise ValueError('Exactly one original XML dataset required')
    source_binding={'source_cpt_sha256':job['source_sha256'],'dataset':job['dataset'],
        'source_query_sha256':_sha(raw_nodes[0].findtext('Query','').encode())}
    captures=json.loads(_read(job['native_captures_file'],job['native_captures_sha256']))
    inputs=[]
    for item in job['snapshots']:
        raw=_read(item['file'],item['sha256']);packet=json.loads(raw)
        compile_snapshot(raw,expected_sha256=item['sha256'],source_id=packet['source_id'],
            context=packet['context'],table=item['table'],max_rows=item['max_rows'])
        origin=packet['context']
        if origin.get('source_binding')!=source_binding or origin.get('parameters')!=job['parameters']:
            raise ValueError('Native typed inputs differ from exact original source/parameters')
        inputs.append({'table':item['table'],'source_id':packet['source_id'],
            'columns':packet['columns'],'rows':sorted(_json(row).decode() for row in packet['rows']),
            'identity':origin['identity'],'source_binding':origin['source_binding'],
            'parameters':origin['parameters'],'recipe_sha256':origin['recipe_sha256'],
            'query_sha256':origin['query_sha256'],'count_query_sha256':origin['count_query_sha256']})
    if len({i['table'] for i in inputs})!=len(inputs):
        raise ValueError('Duplicate native input closure')
    plan=compile_native_bound_batch(datasets[0].query,parameters=job['parameters'],
        input_tables=[i['table'] for i in inputs],object_bindings=job['object_bindings'],
        captures=captures,clock_context=job['clock_context'])
    for result_key,plan_key in [('source_sha256','source_sha256'),('bound_source_sha256','bound_source_sha256'),
            ('program_sha256','sql_sha256'),('parameters_sha256','parameters_sha256'),
            ('bindings_sha256','bindings_sha256'),('captures_sha256','captures_sha256'),
            ('clock_context_sha256','clock_context_sha256'),('guards','guards')]:
        if native.get(result_key)!=plan[plan_key]:
            raise ValueError('Native execution does not bind the recomputed original batch')
    packet,context,_=_context(_read(job['source_context_file'],job['source_context_sha256']),job['source_context_sha256'])
    if any(item['identity']!=packet['identity'] for item in inputs):
        raise ValueError('Native typed input identity differs from measured source context')
    options=_session_options(_read(job['source_options_file'],job['source_options_sha256']),job['source_options_sha256'],packet)
    if type(context.get('compatibility_level')) is not int:
        raise ValueError('Measured source compatibility level required for certification')
    semantic={'database_collation':context['database_collation'],'compatibility_level':context['compatibility_level'],'session_language':context['session_language'],
        'date_first':context['date_first'],'options':{k:v for k,v in options.items() if k not in {'database_name','endpoint'}}}
    for key in ('native_session_before','native_session_after'):
        session=native.get(key,{})
        if session.get('semantic_context')!=semantic or not session.get('query_sha256'):
            raise ValueError('Native applied session differs from measured source context')
    if not _time(native['started_at_utc'])<=_time(native['finished_at_utc']):
        raise ValueError('Invalid native execution observation order')
    manifest=json.loads(_read(evidence['refresh_manifest_file'],evidence['refresh_manifest_sha256']))
    if (manifest.get('state')!='fresh_scoped_inputs_captured' or manifest.get('database_modified') is not False
            or manifest.get('recipe_sha256')!=evidence['refresh_recipe_sha256']
            or manifest.get('source_binding')!=source_binding
            or manifest.get('parameters_sha256')!=_sha(_json(job['parameters']))
            or any(s.get('stable_multiset_bracket') is not True for s in manifest['snapshots'])
            or {s['sha256'] for s in manifest['snapshots']}!={s['sha256'] for s in job['snapshots']}):
        raise ValueError('Complete actual source refresh bracket required')
    recipe_path=evidence.get('refresh_recipe_file')
    if recipe_path is None:
        raise ValueError('Pinned formal refresh recipe required')
    _read(recipe_path,evidence['refresh_recipe_sha256'])
    return {'native_reference_provisional':True,'native_semantic_context':semantic,
        'native_source_identity':packet['identity'],
        'native_source_endpoint':context.get('endpoint'),'native_source_database':context.get('database_name'),
        'native_clock_context':job['clock_context'],
        'native_inputs_sha256':_sha(_json(sorted(inputs,key=lambda v:v['table']))),
        'native_program_sha256':plan['sql_sha256'],'native_bindings_sha256':plan['bindings_sha256'],
        'native_captures_content_sha256':plan['captures_sha256'],
        'native_started_at_utc':native['started_at_utc'],'native_finished_at_utc':native['finished_at_utc']}


def _evidence(receipt,view_id):
    value=receipt['execution_provenance'][view_id]['scratch_reference_replay']
    if value.get('native_reference_provisional') is not True:
        raise ValueError('Reference is not a formal provisional native execution')
    job=json.loads(_read(str(Path(value['attempt_directory'])/'job.json'),value['actual_job_sha256']))
    native=json.loads(_read(value['native_result_file'],value['native_result_sha256']))
    if (native.get('scratch_job_cleaned') is not True or native.get('company_program_executed') is not False
            or native.get('native_batch_executed') is not True or native.get('comparison_authorized') is not False
            or native.get('job_sha256')!=value['actual_job_sha256']
            or native.get('source_cpt_sha256')!=receipt['cpt_sha256']
            or native.get('dataset')!=job['dataset'] or len(native.get('outputs',[]))!=1):
        raise ValueError('Unclean or unauthorized native execution')
    from .scratch_reference import _typed_output
    if receipt['views'][view_id]!=_typed_output(native['outputs'][0],job['max_rows']):
        raise ValueError('Reference values differ from actual native output')
    required={str(Path(__file__).resolve()),str(Path(__file__).with_name('native_batch_compile.py').resolve()),
        str(Path(__file__).with_name('native_batch_execute.py').resolve()),
        str(Path(__file__).with_name('scratch_reference.py').resolve()),
        str(Path(__file__).with_name('scratch_refresh.py').resolve()),
        str((Path(__file__).resolve().parents[1]/'connectors/source_context.py').resolve()),
        str((Path(__file__).resolve().parents[2]/'scripts/replay_native_batch.py').resolve())}
    if not required<=set(value['replay_code_sha256']):
        raise ValueError('Complete native implementation fingerprint inventory required')
    for filename,digest in value['replay_code_sha256'].items():
        _read(filename,digest)
    recomputed=verify_native_attempt(job,native,value)
    if any(value.get(k)!=v for k,v in recomputed.items()):
        raise ValueError('Provisional native evidence was modified')
    return value


def finalize_native_reference_bracket(reference,candidate,reference_after,*,reference_sha,candidate_sha,
        context,views,max_rows,candidate_execution=None):
    """Derive authorization after outer orchestration observed the whole bracket.

    candidate_execution is evaluator-created measured evidence, never job flags:
    context equals the requested explicit clock, semantic_context_before/after
    are actual source probes, started_at_utc/finished_at_utc bracket its query.
    The coordinator must only call this on freshly executed receipts, never on
    imported model artifacts. Returned copies preserve provisional originals.
    """
    if len(views)!=1:
        raise ValueError('Native certification requires one independently bracketed view')
    key=views[0]['id']
    for receipt,sha,role in [(reference,reference_sha,'reference'),(candidate,candidate_sha,'candidate'),
            (reference_after,reference_sha,'reference_after')]:
        if (receipt.get('cpt_sha256')!=sha or receipt.get('context')!=context or
                receipt.get('artifact_role')!=role or receipt.get('complete') is not True or receipt.get('truncated') is not False):
            raise ValueError('Outer native bracket artifact/context/completeness mismatch')
    candidate_execution=candidate_execution or candidate.get('measured_native_context')
    if not isinstance(candidate_execution,dict):
        raise ValueError('Actual measured candidate execution evidence required')
    before=_evidence(reference,key);after=_evidence(reference_after,key)
    for name in ('native_inputs_sha256','native_program_sha256','native_bindings_sha256',
            'native_captures_content_sha256','native_semantic_context','native_clock_context','native_source_identity',
            'native_source_endpoint','native_source_database'):
        if before[name]!=after[name]:
            raise ValueError('Native reference input/program/context bracket changed')
    if before['native_clock_context']!=context.get('measured_execution'):
        raise ValueError('Native reference did not use common benchmark clock')
    for stage in ('before','after'):
        observed=candidate_execution[stage]
        source=observed['source_context'];options=observed['source_options']
        if (source.get('state')!='measured' or options.get('state')!='measured'
                or source.get('database_modified') is not False or options.get('database_modified') is not False
                or source.get('identity')!=before['native_source_identity']
                or options.get('identity')!=source['identity']):
            raise ValueError('Candidate measured source identity differs from native input source')
        context_values=source['context'];option_values=options['context']
        if (not before['native_source_endpoint'] or not before['native_source_database']
                or context_values.get('endpoint')!=before['native_source_endpoint']
                or option_values.get('endpoint')!=before['native_source_endpoint']
                or context_values.get('database_name')!=before['native_source_database']
                or option_values.get('database_name')!=before['native_source_database']):
            raise ValueError('Candidate measured physical source endpoint/database differs')
        actual={'database_collation':context_values['database_collation'],
            'compatibility_level':context_values['compatibility_level'],
            'session_language':context_values['session_language'],'date_first':context_values['date_first'],
            'options':{k:v for k,v in option_values.items() if k not in {'database_name','endpoint'}}}
        if actual!=before['native_semantic_context']:
            raise ValueError('Candidate actual measured semantic context differs')
    if (candidate_execution.get('clock_context')!=before['native_clock_context'] or
            candidate_execution.get('policy')!='native_bound_batch_measured' or
            candidate_execution.get('company_database_modified') is not False or
            candidate_execution.get('cpt_sha256')!=candidate_sha):
        raise ValueError('Candidate actual measured context differs from native reference')
    if not (_time(before['native_finished_at_utc'])<=_time(candidate_execution['started_at'])
            <=_time(candidate_execution['finished_at'])<=_time(after['native_started_at_utc'])):
        raise ValueError('Actual candidate execution was not bracketed by native references')
    a,ar=_table(reference['views'][key],max_rows);b,br=_table(reference_after['views'][key],max_rows)
    if a!=b or Counter(ar)!=Counter(br):
        raise ValueError('Complete native reference output bracket changed')
    # This proof awards comparability, never correctness. The normal comparator
    # still checks every field and retains missing/extra/duplicate candidate rows.
    certificate={'policy':'observed_native_reference_input_and_output_bracket_v1',
        'reference_cpt_sha256':reference_sha,'candidate_cpt_sha256':candidate_sha,
        'view_id':key,'context_sha256':_sha(_json(context)),
        'input_multiset_sha256':before['native_inputs_sha256'],
        'reference_before_result_sha256':before['native_result_sha256'],
        'reference_after_result_sha256':after['native_result_sha256'],
        'candidate_execution_sha256':_sha(_json(candidate_execution)),
        'candidate_receipt_sha256':_sha(_json(candidate)),
        'historical_finereport_session_equivalence_verified':False,
        'multi_table_atomicity_verified':False,'business_correctness_verified':False}
    result=[]
    for receipt in (reference,reference_after):
        copied=deepcopy(receipt);copied['comparison_authorized']=True
        copied.pop('comparison_unavailable_reason',None)
        copied['native_comparison_certification']=certificate
        result.append(copied)
    return result[0],result[1],certificate
