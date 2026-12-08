"""Sequential source-only generation, followed by isolated private evaluation.

No evaluator job is opened until *all* generation attempts finish. Transport is
executor owned; it never crosses the generation-job boundary.
"""
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import uuid

from report_agent.evidence.clues import semantic_terms
from report_agent.evidence.index import EvidenceRecord, NormalizedEvidenceIndex
from report_agent.evidence.retriever import EnterpriseEvidenceRetriever
from report_agent.evidence.schema_scope import TABLE_PREFIX, COLUMN_PREFIX
from report_agent.evidence.sample_feedback import freeze_sample_receipts
from report_agent.connectors.registered_catalog import _metadata_integer
from report_agent.execution.shared_validation import validate_evidenced_read_only_sql
from report_agent.connectors.preview_protocol import PreviewExecutionError, EvidenceTransportUnavailable
from report_agent.migration.cpt_case import load_private_cpt_case
from report_agent.migration.generation_job import (generate_report, _load_generation_source_contracts,
                                                   _load_generation_evidence, _metadata_snapshot)
from report_agent.ingestion.cpt_dependencies import audit_cpt_dependencies
from report_agent.reporting.partial_delivery import deliver_partial_report
from report_agent.reporting.scoped_queries import query_scopes
from .result_job import read, write, digest, run_job
from .result_equivalence import _cell


def export_differences(results):
    """Private diagnostic column multisets; no invented row alignment."""
    for reference in Path(results).rglob('reference-receipt.json'):
        candidate=reference.with_name('candidate-receipt.json')
        if not candidate.exists(): continue
        certified=reference.with_name('reference-certified-receipt.json')
        a=read(certified if certified.exists() else reference);b=read(candidate); differences=[]
        if not all(r.get('complete') is True and not r.get('truncated') for r in [a,b]): continue
        def values(table,index,column):
            if 'row_multiplicities' in table:
                from .complete_relation import exact_relation_counters
                return exact_relation_counters(table)[2][column['name']]
            return Counter(_cell(row[index],column['type']) for row in table['rows'])
        for view,table in a.get('views',{}).items():
            other=b.get('views',{}).get(view,{'columns':[],'rows':[]})
            for i,column in enumerate(table['columns']):
                matching=[(j,c) for j,c in enumerate(other['columns']) if c['name']==column['name']]
                left=values(table,i,column)
                right=Counter()
                if matching:
                    j,c=matching[0];right=values(other,j,c)
                differences.append({'view':view,'field':column['name'],'reference_type':column['type'],
                    'candidate_type':matching[0][1]['type'] if matching else None,
                    'comparison_scope':'column_multiset_only','reference_count':sum(left.values()),'candidate_count':sum(right.values()),
                    'missing':[{'typed_value':[str(x) if isinstance(x,Decimal) else x for x in v],'count':n} for v,n in (left-right).items()],
                    'extra':[{'typed_value':[str(x) if isinstance(x,Decimal) else x for x in v],'count':n} for v,n in (right-left).items()]})
        write(reference.with_name('field-differences.json'),differences)


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _quote(value):
    return '[' + value.replace(']', ']]') + ']'


def _literal(value):
    return "N'" + value.replace("'", "''") + "'"


def _index(tables, columns, *, live=True):
    sha = _hash([tables, columns]); records = []; kinds = {}; ordinals = {}
    for table in tables:
        name = table['TABLE_SCHEMA'] + '.' + table['TABLE_NAME']; ref = TABLE_PREFIX + name
        records.append(EvidenceRecord(ref, 'u9', name, name, '', tuple(semantic_terms(name)), (), sha))
        kinds[ref] = 'view' if table.get('TABLE_TYPE') == 'VIEW' else 'table'
        for column in columns.get(name, []):
            field = column['COLUMN_NAME']; typ = column['DATA_TYPE']
            if column.get('ORDINAL_POSITION') is not None:
                ordinals[COLUMN_PREFIX + name + '.' + field] = _metadata_integer(column['ORDINAL_POSITION'], minimum=1, maximum=2147483647)
            records.append(EvidenceRecord(COLUMN_PREFIX + name + '.' + field, 'u9', field,
                field + ' (' + typ + ')', ref, tuple(semantic_terms(field)), (ref,), sha))
    config = {'origin': 'live-u9-catalog', 'live_schema_hash': sha, 'object_types': kinds,
              'column_ordinals': ordinals} if live else {'origin': 'unavailable'}
    return NormalizedEvidenceIndex(1, tuple(records), {'u9': sha}, config)


def _fetch(transport, sql, limit):
    rows = transport.fetch(sql, limit)
    if not isinstance(rows, list) or len(rows) >= limit:
        raise ValueError('Metadata budget exceeded or invalid transport rows')
    return rows


def prepare_case(case, runtime, inventory, transport, directory):
    """Select names first, then capture complete fields; sample only gated SQL."""
    source = load_private_cpt_case(case['source_cpt'], report_id=case['case_id'])
    if source.source_sha256 != case['source_sha256']:
        raise ValueError('Source CPT fingerprint mismatch')
    retriever = EnterpriseEvidenceRetriever(_index(inventory, {}), {},
        retrieval_budget=runtime.get('retrieval_budget', 40), table_budget=runtime.get('table_budget', 20),
        max_schema_records=runtime.get('max_schema_records', 5000))
    selected = set(); failures = []
    for dataset in source.datasets:
        if dataset.kind != 'sql': continue
        try:
            selected.update(retriever.select_catalog_tables(case['case_id'], dataset, request_text=case['name']))
        except Exception as exc:
            failures.append({'stage': 'selection', 'dataset_id': dataset.dataset_id, 'error_type': type(exc).__name__})
    tables = []; columns = {};transport_stopped=False
    for table in inventory:
        name = table['TABLE_SCHEMA'] + '.' + table['TABLE_NAME']
        if TABLE_PREFIX + name not in selected: continue
        sql = ('SELECT TOP (5001) TABLE_SCHEMA,TABLE_NAME,COLUMN_NAME,DATA_TYPE,ORDINAL_POSITION '
               'FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=' + _literal(table['TABLE_SCHEMA']) +
               ' AND TABLE_NAME=' + _literal(table['TABLE_NAME']) + ' ORDER BY ORDINAL_POSITION')
        try:
            rows = _fetch(transport, sql, 5001)
            if not rows: raise ValueError('No measured columns')
            # FineReport may encode metadata numbers as canonical decimal text.
            # Normalize before indexing or sampling; lexical order puts 10 before 2.
            rows = [{**row, 'ORDINAL_POSITION': _metadata_integer(
                row['ORDINAL_POSITION'], minimum=1, maximum=2147483647)} for row in rows]
            if len({row['ORDINAL_POSITION'] for row in rows}) != len(rows):
                raise ValueError('Duplicate column ordinal')
            rows.sort(key=lambda row: row['ORDINAL_POSITION'])
            columns[name] = rows; tables.append(table)
            write(directory / ('schema-' + _hash(name)[:12] + '.json'), {'sql': sql, 'rows': rows})
        except Exception as exc:
            failures.append({'stage': 'columns', 'table': name, 'error_type': type(exc).__name__})
            if isinstance(exc,EvidenceTransportUnavailable):
                transport_stopped=True;break
    index = _index(tables, columns, live=bool(tables))
    readiness={TABLE_PREFIX+t['TABLE_SCHEMA']+'.'+t['TABLE_NAME']:{
        'resource_ref':TABLE_PREFIX+t['TABLE_SCHEMA']+'.'+t['TABLE_NAME'],
        'source_catalog_hash':index.source_hashes['u9'],'status':'not_probed',
        'query_sha256':None,'collected_at':None} for t in tables}
    excluded=set();execution_receipts=[]
    def sample_fetch(sql,refs,*,full_projection=False):
        nonlocal transport_stopped
        # Only an execution error raised after this physical gate can affect
        # availability. Local validation failures never prove a DB denial.
        limit=1 if full_projection else 3
        validate_evidenced_read_only_sql(sql,limit,'tsql',refs)
        owners=[ref for ref in refs if ref.startswith(TABLE_PREFIX)]
        event={'resource_refs':owners,'source_catalog_hash':index.source_hashes['u9'],
            'query_sha256':hashlib.sha256(sql.encode()).hexdigest(),
            'collected_at':datetime.now(timezone.utc).isoformat(),
            'probe_kind':'column_chunk_coverage' if full_projection else 'bounded_sample',
            'column_refs':[r for r in refs if r.startswith(COLUMN_PREFIX)]}
        try:
            rows=transport.fetch(sql,limit)
        except Exception as exc:
            if isinstance(exc,EvidenceTransportUnavailable):transport_stopped=True
            denied=isinstance(exc,PreviewExecutionError) and exc.diagnostic.get('category')=='sql_permission_denied'
            event.update(status='permission_denied' if denied else 'unknown_execution_failure',
                diagnostic=getattr(exc,'diagnostic',{'error_type':type(exc).__name__}))
            execution_receipts.append(event)
            # A multi-resource failure does not identify the failing resource.
            if full_projection and len(owners)==1:
                readiness[owners[0]].update({k:v for k,v in event.items() if k!='resource_refs'})
                if denied:excluded.add(owners[0])
            raise
        event.update(status='column_chunk_succeeded' if full_projection else 'sample_succeeded',sample_row_count=len(rows))
        execution_receipts.append(event)
        for ref in owners:
            if full_projection and readiness[ref]['status']!='permission_denied':
                readiness[ref].update({k:v for k,v in event.items() if k!='resource_refs'})
        return rows
    # Cover all captured fields in <=80-column TOP 1 chunks, below FineReport's
    # 100-column preview limit. These are separate execution probes, never an
    # atomic relation or business result assembled from column fragments.
    for table in tables:
        if transport_stopped:break
        name=table['TABLE_SCHEMA']+'.'+table['TABLE_NAME']
        fields=columns[name];chunks=[];ref=TABLE_PREFIX+name
        for start in range(0,len(fields),80):
            group=fields[start:start+80]
            sql='SELECT TOP (1) '+','.join(_quote(c['COLUMN_NAME']) for c in group)+' FROM '+_quote(table['TABLE_SCHEMA'])+'.'+_quote(table['TABLE_NAME'])
            refs=(ref,)+tuple(COLUMN_PREFIX+name+'.'+c['COLUMN_NAME'] for c in group)
            prior=len(execution_receipts)
            try:sample_fetch(sql,refs,full_projection=True)
            except Exception as exc:
                failures.append({'stage':'resource_readiness','table':name,'error_type':type(exc).__name__})
            if len(execution_receipts)>prior:chunks.append(dict(execution_receipts[-1]))
            if transport_stopped or ref in excluded:break
        attempted=sum(len(c['column_refs']) for c in chunks)
        succeeded=sum(len(c['column_refs']) for c in chunks if c['status']=='column_chunk_succeeded')
        status=('permission_denied' if ref in excluded else 'column_chunk_coverage_succeeded' if succeeded==len(fields)
            else 'unknown_execution_failure' if chunks else 'not_probed')
        readiness[ref].update(status=status,column_chunks=chunks,column_count=len(fields),
            column_chunk_coverage=attempted/len(fields),successful_column_chunk_coverage=succeeded/len(fields),
            coverage_scope='separate TOP 1 column chunks; not one full query or atomic snapshot')
    if excluded:
        tables=[t for t in tables if TABLE_PREFIX+t['TABLE_SCHEMA']+'.'+t['TABLE_NAME'] not in excluded]
        columns={t['TABLE_SCHEMA']+'.'+t['TABLE_NAME']:columns[t['TABLE_SCHEMA']+'.'+t['TABLE_NAME']] for t in tables}
        # Rebuild source hashes before freezing any bounded samples. Never
        # relabel old observations as belonging to a different catalog.
        index=_index(tables,columns,live=bool(tables))
    # Prioritize business headers before dimension/category tables.
    useful = {'docno', 'businessdate', 'status', 'org', 'id', 'code', 'name', 'sysmlflag'}
    ranked = sorted(tables, key=lambda t: (-sum(c['COLUMN_NAME'].lower() in {'docno','businessdate','status','org'}
                    for c in columns[t['TABLE_SCHEMA']+'.'+t['TABLE_NAME']]), t['TABLE_NAME']))
    for table in ranked[:6]:
        if transport_stopped:break
        name = table['TABLE_SCHEMA'] + '.' + table['TABLE_NAME']; ref = TABLE_PREFIX + name
        fields = sorted(columns[name], key=lambda c: (c['COLUMN_NAME'].lower() not in useful, c['ORDINAL_POSITION']))[:12]
        sql = 'SELECT TOP (3) ' + ','.join(_quote(c['COLUMN_NAME']) for c in fields) + ' FROM ' + _quote(table['TABLE_SCHEMA']) + '.' + _quote(table['TABLE_NAME'])
        refs = (ref,) + tuple(COLUMN_PREFIX + name + '.' + c['COLUMN_NAME'] for c in fields)
        try:
            rows = sample_fetch(sql,refs)
            receipt = {'status': 'ok', 'sql': sql, 'query_sha256': hashlib.sha256(sql.encode()).hexdigest(),
                       'collected_at': datetime.now(timezone.utc).isoformat(), 'rows': rows}
            plan = {'sql': sql, 'schema_refs': refs, 'max_rows': 3, 'scope': 'bounded source-selected preview; no business approval'}
            index = freeze_sample_receipts(index, [plan], [receipt])
            write(directory / ('sample-' + _hash(name)[:12] + '.json'), receipt)
        except Exception as exc:
            failures.append({'stage': 'sample', 'table': name, 'error_type': type(exc).__name__})
    label=case.get('organization_label')
    lookup_state='unknown_missing_source_label' if not label else 'unknown_uncaptured_organization_schema'
    if label and not transport_stopped:
        for table in tables:
            name=table['TABLE_SCHEMA']+'.'+table['TABLE_NAME'];partner=name+'_Trl'
            if {TABLE_PREFIX+name,TABLE_PREFIX+partner}&excluded:continue
            if 'organization' not in semantic_terms(name) or partner not in columns: continue
            base={c['COLUMN_NAME'].casefold():c['COLUMN_NAME'] for c in columns[name]}
            translated={c['COLUMN_NAME'].casefold():c['COLUMN_NAME'] for c in columns[partner]}
            if not {'id','code'}<=base.keys() or not {'id','name'}<=translated.keys(): continue
            # Escape LIKE metacharacters so the source label is treated literally.
            pattern=str(label).replace('[','[[]').replace('%','[%]').replace('_','[_]')
            sql=('SELECT TOP (3) o.'+_quote(base['id'])+' AS OrganizationID,o.'+_quote(base['code'])+
                ' AS OrganizationCode,t.'+_quote(translated['name'])+' AS OrganizationName'+
                (',t.'+_quote(translated['sysmlflag'])+' AS Language' if 'sysmlflag' in translated else '')+
                ' FROM '+_quote(table['TABLE_SCHEMA'])+'.'+_quote(table['TABLE_NAME'])+' o JOIN '+
                _quote(table['TABLE_SCHEMA'])+'.'+_quote(table['TABLE_NAME']+'_Trl')+' t ON o.'+
                _quote(base['id'])+'=t.'+_quote(translated['id'])+' WHERE t.'+_quote(translated['name'])+
                ' LIKE '+_literal('%'+pattern+'%')+' ORDER BY o.'+_quote(base['id']))
            refs=tuple(r.ref_id for r in index.records if r.ref_id in {TABLE_PREFIX+name,TABLE_PREFIX+partner}
                or r.parent_ref in {TABLE_PREFIX+name,TABLE_PREFIX+partner})
            try:
                receipt={'status':'ok','sql':sql,'query_sha256':hashlib.sha256(sql.encode()).hexdigest(),
                    'collected_at':datetime.now(timezone.utc).isoformat(),'rows':sample_fetch(sql,refs)}
                plan={'sql':sql,'schema_refs':refs,'max_rows':3,
                    'scope':'source-label lookup only; structural sample, not approved financial mapping; multiple matches unresolved'}
                index=freeze_sample_receipts(index,[plan],[receipt])
                write(directory/('organization-label-'+_hash(name)[:12]+'.json'),receipt)
                lookup_state='sample_captured_no_business_approval'
            except Exception as exc:
                failures.append({'stage':'source_organization_label','table':name,'error_type':type(exc).__name__})
                lookup_state='unknown_lookup_failed'
            break
    pending=[{**readiness[ref],'manager_action':'Investigate confirmed execution permission denial; no permission changes authorized'} for ref in sorted(excluded)]
    pending.extend({**event,'manager_action':'Investigate bounded-sample permission denial; not sufficient to exclude a full resource; no permission changes authorized'}
        for event in execution_receipts if event['status']=='permission_denied' and event['probe_kind']!='column_chunk_coverage')
    packet={'generation_catalog_hash':index.source_hashes['u9'],'transport_stopped':transport_stopped,'resources':list(readiness.values()),'execution_receipts':execution_receipts,'pending_investigation':pending}
    write(directory/'resource-readiness.json',packet)
    config=dict(index.config)
    config['resource_readiness']={'source_catalog_hash':index.source_hashes['u9'],
        'transport_stopped':transport_stopped,
        'resources':[{k:v for k,v in r.items() if k!='diagnostic'} for r in readiness.values()],
        'excluded_resource_refs':sorted(excluded),'receipt_hash':_hash(packet)}
    index=NormalizedEvidenceIndex(index.version,index.records,index.source_hashes,config)
    write(directory / 'preparation.json', {'failures': failures, 'measured_tables': len(tables),'source_organization_lookup':lookup_state})
    if hasattr(transport,'export_namespace_bindings'):
        index=transport.export_namespace_bindings(index)
    return index


def _transport(config):
    from report_agent.connectors.finereport_readonly import FineReportReadonlyTransport
    path=Path(config);value=read(path)
    if value.get('kind')=='registered_composite_catalog_v1':
        from report_agent.connectors.composite_catalog import CompositeCatalogTransport
        value['profiles_file']=str((path.parent/value['profiles_file']).resolve())
        return CompositeCatalogTransport(value)
    value['credentials_file']=str((path.parent/value['credentials_file']).resolve())
    return FineReportReadonlyTransport(value)


def _recover_delivery(case, runtime, directory, target_connection, generation, error_type, stage,
                      *, source_contracts_unavailable_reason=None):
    """Recover a source-bound partial delivery after an outer-stage failure.

    Never reuse SQL from an unbound checkpoint or the U8 input. The formal
    delivery adapter independently recompiles every retained implementation.
    """
    source_path = Path(case['source_cpt'])
    raw = source_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != case['source_sha256']:
        raise ValueError('Source CPT fingerprint mismatch')
    source = load_private_cpt_case(source_path, report_id=case['case_id'])
    audit = audit_cpt_dependencies(source_path)
    if source.source_sha256 != case['source_sha256'] or audit['source_sha256'] != case['source_sha256']:
        raise ValueError('CPT changed during recovery preflight')
    if audit['duplicate_definition_names']:
        raise ValueError('Ambiguous CPT dataset definitions')
    scopes = query_scopes(raw)
    definitions = {row['source_dataset_id'] for row in scopes if row['top_level']}
    datasets = [d for d in source.datasets if d.dataset_id in definitions]
    if source_contracts_unavailable_reason is not None:
        if source_contracts_unavailable_reason!='evaluation_file_alias':raise ValueError('Invalid source contract recovery reason')
        contracts={};contract_tasks=[{'kind':'source_contract_unavailable_or_incomplete',
            'metadata_field':'source_contracts_file','reason_code':source_contracts_unavailable_reason}]
    else:
        contracts, contract_tasks, _ = _load_generation_source_contracts(case.get('source_contracts_file'), raw)
    contract_status = ('unavailable_or_incomplete' if contract_tasks else
                       'verified' if case.get('source_contracts_file') else 'not_provided')

    max_rows = runtime.get('max_rows', 2000)
    if type(max_rows) is not int or max_rows <= 0:
        max_rows = 2000
    job = {'max_rows': max_rows, 'query_scope_mode':(generation or {}).get('query_scope_mode',runtime.get('query_scope_mode','bounded_query_v1')), 'target_connection': target_connection, 'delivery_technical_tasks': [
        {'kind': 'outer_generation_failure', 'stage': stage, 'error_type': error_type,
         'owner': 'framework_manager', 'requires_company_answer': False}]}
    job['delivery_technical_tasks'].extend({**task, 'owner': 'framework_manager',
        'requires_company_answer': False} for task in contract_tasks)
    if not isinstance(target_connection, str) or not target_connection.strip():
        raise ValueError('Target named connection required')
    parameter_types = (generation or {}).get('parameter_types', {})
    if isinstance(parameter_types, dict) and all(isinstance(k, str) and k.isidentifier() and
            v in {'date', 'bigint', 'nvarchar(max)'} for k, v in parameter_types.items()):
        job['parameter_types'] = parameter_types
    index_path = directory / 'evidence.json'
    index, evidence_tasks, _ = _load_generation_evidence(index_path)
    job['delivery_technical_tasks'].extend({**task, 'owner': 'framework_manager',
        'requires_company_answer': False} for task in evidence_tasks)
    items = {}
    checkpoint = directory / 'generation' / 'checkpoint.json'
    if checkpoint.exists():
        frozen = read(checkpoint)
        controls = frozen.get('controls', {})
        if (not generation or controls.get('job') != generation or
                controls.get('source_sha256') != case['source_sha256'] or
                controls.get('index_hash') != index.index_hash or
                controls.get('source_output_contracts', {}) != contracts):
            raise ValueError('Recovery checkpoint fingerprint mismatch')
        items = frozen['items']
    # Per-dataset technical reasons survive in pending-review.json. Existing
    # successful/generated rows are retained and rechecked by the adapter.
    items = dict(items)
    for d in datasets:
        items.setdefault(d.dataset_id, {'state': 'failed', 'error_type': 'outer_' + error_type})
    recovery = directory / 'recovery-delivery'
    recovery.mkdir(exist_ok=True, mode=0o700)
    refs = tuple(row.ref_id for row in index.records if row.ref_id.startswith('schema:u9:'))
    delivered = deliver_partial_report(raw, datasets, audit, items, contracts, job, recovery, refs)
    result = dict(delivered, state='generation_blocked', candidate_generated=False,
                  independent_review_passed=False, human_approved=False,
                  source_contract_status=contract_status,
                  outer_failure={'error_type': error_type, 'stage': stage, 'owner': 'framework_manager',
                                 'stage_scope': 'caller boundary; not proof of model invocation',
                                 'requires_company_answer': False},
                  generation_tokens=sum(row.get('generation_tokens', 0) for row in items.values()),
                  preparation_tokens=sum(row.get('preparation_tokens', 0) for row in items.values()),
                  usage_complete=False)
    write(recovery / 'result.json', result)
    return result


_SOURCE_GUIDANCE_FIELDS = ('requirements_file','human_guides_file','feedback_resolution_file')


def _is_evaluation_file(source,evaluation_files):
    # Identity checks read filesystem metadata only, never evaluator contents.
    return source in evaluation_files or any(
        source.exists() and path.exists() and source.samefile(path) for path in evaluation_files)


def _freeze_source_guidance(case, resolve, directory, evaluation_files):
    """Copy only explicitly declared original guidance, never evaluator files."""
    pins={};forwarded={};requirements=''
    for key in _SOURCE_GUIDANCE_FIELDS:
        if key not in case:continue
        if not isinstance(case[key],str) or not case[key]:raise ValueError('Explicit source guidance file required')
        source=Path(resolve(case[key])).resolve()
        if _is_evaluation_file(source,evaluation_files):raise ValueError('Source guidance cannot be an evaluation job')
        raw=_metadata_snapshot(source)
        folder=directory/'source-guidance-inputs';folder.mkdir(exist_ok=True)
        target=folder/(key+('.txt' if key=='requirements_file' else '.json'))
        dependencies=[]
        if key=='feedback_resolution_file':
            # Keep the existing confirmed-guidance/source-record validator and
            # relative archive layout. Do not silently detach a ledger from its
            # original feedback records when staging the child generation job.
            from report_agent.review.feedback_resolution import validate_source
            ledger=json.loads(raw.decode('utf-8-sig'))
            target=folder/'feedback-resolution'/'resolution.json'
            target.parent.mkdir(exist_ok=True)
            for entry in ledger['entries']:
                ref=entry['source']
                dependency=(source.parent/ref['path']).resolve()
                if _is_evaluation_file(dependency,evaluation_files):raise ValueError('Source guidance cannot depend on an evaluation job')
                validate_source(source.parent,ref,ledger['report_id'],entry['feedback_ref'])
                content=_metadata_snapshot(dependency)
                if hashlib.sha256(content).hexdigest()!=ref['sha256']:raise ValueError('Feedback source fingerprint changed')
                copied=target.parent/ref['path']
                if copied.resolve()==target.resolve():raise ValueError('Feedback source collides with frozen ledger')
                copied.parent.mkdir(parents=True,exist_ok=True)
                copied.write_bytes(content)
                dependencies.append({'file':str(dependency),'sha256':ref['sha256'],'frozen_file':str(copied)})
        target.write_bytes(raw)
        pins[key]={'file':str(source),'sha256':hashlib.sha256(raw).hexdigest(),'frozen_file':str(target)}
        if dependencies:pins[key]['dependencies']=dependencies
        if key=='requirements_file':requirements=raw.decode('utf-8-sig')
        else:forwarded[key]=str(target)
    if pins:write(directory/'source-guidance.json',pins)
    return requirements,forwarded


def run_batch(job_path, *, phase='all', transport_factory=None, generator=None, evaluator=None):
    if phase not in {'generate', 'evaluate', 'all'}: raise ValueError('Invalid phase')
    transport_factory = transport_factory or _transport
    generator = generator or generate_report; evaluator = evaluator or run_job
    path = Path(job_path).resolve(); job = read(path); output = Path(job['output'])
    if not output.is_absolute(): raise ValueError('Absolute private output required')
    def resolve(value): return str((path.parent / value).resolve())
    cases = job['cases']; ids = [c['case_id'] for c in cases]
    if not cases or len(set(ids)) != len(ids) or any(not re.fullmatch(r'[A-Za-z0-9_-]+', v) for v in ids):
        raise ValueError('Unique safe case IDs required')
    runtime = job['runtime']
    from report_agent.orchestration.single_model import require_single_model
    require_single_model(runtime.get('architecture','monolithic_c'))
    evaluation_files={Path(resolve(case['evaluation_job'])).resolve() for case in cases
                      if isinstance(case.get('evaluation_job'),str) and case['evaluation_job']}
    for key, cap in [('table_budget',20), ('max_schema_records',5000)]:
        value = runtime.get(key, cap)
        if type(value) is not int or not 1 <= value <= cap: raise ValueError('Invalid '+key)
    if phase == 'evaluate':
        progress = read(output / 'progress.json')
        if progress.get('source_manifest_hash') != _hash(cases): raise ValueError('Frozen case manifest changed')
        if not progress.get('generation_complete'): raise ValueError('Generation phase incomplete')
    else:
        output.mkdir(parents=True, exist_ok=False)
        progress = {'source_manifest_hash': _hash(cases), 'generation_complete': False, 'cases': [], 'phase': 'generate'}
        write(output / 'progress.json', progress)
        transport = None; inventory = []; inventory_error = None
        try:
            transport = transport_factory(resolve(job['transport_config'])); transport.preflight()
            sql = 'SELECT TOP (5001) TABLE_SCHEMA,TABLE_NAME,TABLE_TYPE FROM INFORMATION_SCHEMA.TABLES ORDER BY TABLE_SCHEMA,TABLE_NAME'
            inventory = _fetch(transport, sql, 5001)
            write(output / 'inventory.json', {'sql': sql, 'rows': inventory})
        except Exception as exc: inventory_error = type(exc).__name__
        try:
            for case in cases:
                record = {'case_id': case['case_id'], 'generation_state': 'preparing', 'score': None, 'field_accuracy': None}
                progress['cases'].append(record); progress['current_case'] = case['case_id']; write(output/'progress.json',progress)
                directory = output / case['case_id']; directory.mkdir()
                generation = None; stage = 'source_preflight';source_contracts_unavailable_reason=None
                local = {**case, 'source_cpt': resolve(case['source_cpt'])}
                if case.get('source_contracts_file'):
                    local['source_contracts_file'] = resolve(case['source_contracts_file'])
                try:
                    if local.get('source_contracts_file') and _is_evaluation_file(Path(local['source_contracts_file']),evaluation_files):
                        stage='source_metadata_isolation'
                        source_contracts_unavailable_reason='evaluation_file_alias'
                        write(directory/'source-metadata-isolation.json',{'metadata_field':'source_contracts_file',
                            'declared_path':local['source_contracts_file'],'reason_code':source_contracts_unavailable_reason,
                            'state':'blocked_before_metadata_read','forwarded_to_generation':False})
                        local.pop('source_contracts_file')
                        raise ValueError('Source output contracts cannot be an evaluation job')
                    label = case.get('organization_label') or job.get('source_organization_labels',{}).get(case['case_id'])
                    local['organization_label'] = label
                    stage = 'evidence_preparation'
                    try:
                        if inventory_error: raise RuntimeError(inventory_error)
                        index = prepare_case(local, runtime, inventory, transport, directory)
                        if index.config.get('resource_readiness',{}).get('transport_stopped'):
                            inventory_error='EvidenceTransportUnavailable'
                    except Exception as exc:
                        index = _index([], {}, live=False)
                        write(directory/'preparation.json', {'state':'unavailable','error_type':type(exc).__name__})
                    index.save(directory/'evidence.json')
                    stage = 'generation_configuration'
                    prompt = Path(__file__).resolve().parents[1]/'prompts'/'benchmark_migration.txt'
                    requirements = prompt.read_text(encoding='utf8')
                    original_requirements,source_guidance=_freeze_source_guidance(case,resolve,directory,evaluation_files)
                    if original_requirements:requirements+='\n'+original_requirements
                    if label: requirements += '\nSource-only company label (not an approved U9 code): '+str(label)
                    # Source guidance may already contain CRLF. Text-mode writes
                    # on Windows would expand that to CRCRLF and alter the prompt.
                    (directory/'requirements.txt').write_bytes(requirements.encode('utf8'))
                    allowed = {'model','reasoning','architecture','preparation','codex_home','codex_executable','max_rows','retrieval_budget','table_budget','max_schema_records','retry_budget','timeout_seconds','query_scope_mode','evidence_feedback'}
                    generation = {k:v for k,v in runtime.items() if k in allowed}
                    generation.update(source_guidance)
                    generation.update(report_id=case['case_id'],source_report_name=case['name'],source_cpt=local['source_cpt'],
                        source_sha256=case['source_sha256'], evidence_index=str(directory/'evidence.json'), requirements_file=str(directory/'requirements.txt'),
                        output=str(directory/'generation'), target_connection=job.get('target_connection','TARGET_READONLY'))
                    if runtime.get('evidence_feedback',{}).get('enabled'):
                        inventory_file=output/'inventory.json'
                        if not inventory_file.exists():write(inventory_file,{'rows':inventory,'state':'unavailable' if inventory_error else 'captured'})
                        generation['evidence_feedback']={**runtime['evidence_feedback'],
                            'inventory_file':str(inventory_file),'inventory_sha256':digest(inventory_file),
                            'transport_config':resolve(job['transport_config'])}
                    if case.get('source_contracts_file'):
                        generation['source_contracts_file']=resolve(case['source_contracts_file'])
                    stage = 'source_preflight'
                    source=load_private_cpt_case(local['source_cpt'],report_id=case['case_id'])
                    if source.source_sha256!=case['source_sha256']: raise ValueError('Source CPT fingerprint mismatch')
                    stage = 'parameter_contract'
                    parameter_types={p:'nvarchar(max)' for dataset in source.datasets for p in dataset.parameters if p.isidentifier()}
                    overrides=runtime.get('parameter_types',{})
                    if not isinstance(overrides,dict) or any(not isinstance(k,str) or not k.isidentifier() or v not in {'date','bigint','nvarchar(max)'} for k,v in overrides.items()):
                        raise ValueError('Invalid explicit scalar parameter types')
                    parameter_types.update(overrides)
                    generation['parameter_types']=parameter_types
                    generation.setdefault('max_rows',2000);generation.setdefault('retrieval_budget',40)
                    write(directory/'generation-job.json',generation)
                    stage = 'generation_entrypoint'
                    if generation.get('evidence_feedback',{}).get('enabled'):
                        result=generator(directory/'generation-job.json',live=True,evidence_transport=transport,evidence_inventory=inventory)
                    else:result = generator(directory/'generation-job.json', live=True)
                    stage = 'delivery_verification'
                    delivered = result.get('delivery_file') or result.get('candidate_file')
                    record.update(generation_state=result.get('state'), generation=result)
                    if not delivered:
                        raise ValueError('Generator returned no delivery')
                    record.update(delivered_file=str(Path(delivered).resolve()), delivered_sha256=digest(delivered))
                except Exception as exc:
                    record.update(generation_state='blocked', error_type=type(exc).__name__, failure_stage=stage)
                    try:
                        recovered = _recover_delivery(local, runtime, directory,
                            job.get('target_connection', 'TARGET_READONLY'), generation, type(exc).__name__, stage,
                            source_contracts_unavailable_reason=source_contracts_unavailable_reason)
                        record.update(generation=recovered, delivered_file=recovered['delivery_file'],
                                      delivered_sha256=recovered['delivery_sha256'])
                    except Exception as recovery_error:
                        # Explicitly distinguish rejected inputs/recovery failures
                        # from delivered but incomplete report implementations.
                        record.update(report_delivered=False,
                                      delivery_error_type=type(recovery_error).__name__)

                write(output/'progress.json',progress)
                print(json.dumps({'case_id':case['case_id'],'generation_state':record['generation_state']}),flush=True)
        finally:
            if transport is not None:
                try: transport.close()
                except Exception as exc: progress['transport_close_error']=type(exc).__name__
        progress['generation_complete']=True; write(output/'progress.json',progress)
    if phase in {'all','evaluate'}:
        progress['phase']='evaluate'
        for case, record in zip(cases,progress['cases']):
            progress['current_case']=case['case_id']; write(output/'progress.json',progress)
            try:
                if not record.get('delivered_file'): raise ValueError('No delivery available')
                delivered=Path(record['delivered_file'])
                if digest(delivered)!=record['delivered_sha256']: raise ValueError('Delivered file changed')
                evaluation_path=Path(resolve(case['evaluation_job'])); evaluation=read(evaluation_path)
                for key in ['reference_cpt','candidate_results','reference_results','generation_job']:
                    if key in evaluation: evaluation[key]=str((evaluation_path.parent/evaluation[key]).resolve())
                evaluation['candidate_cpt']=str(delivered);evaluation['candidate_sha256']=record['delivered_sha256']
                if not evaluation.get('reference_sha256'): raise ValueError('Frozen reference hash required')
                directory=output/case['case_id']/('evaluation-'+uuid.uuid4().hex);directory.mkdir()
                write(directory/'job.json',evaluation)
                result=evaluator(directory/'job.json',directory/'results',execute=True)
                record.update(evaluation=result,score=result.get('score'),field_accuracy=result.get('field_accuracy'))
                record.update(primary_metric=result.get('primary_metric'),primary_score=result.get('primary_score'),
                              field_score=result.get('field_score'))
                try: export_differences(directory/'results')
                except Exception as exc: record['difference_export_error']=type(exc).__name__
            except Exception as exc: record.update(score=None,field_accuracy=None,evaluation={'state':'unavailable','error_type':type(exc).__name__})
            write(output/'progress.json',progress)
            print(json.dumps({'case_id':case['case_id'],'evaluation_state':record['evaluation'].get('state')}),flush=True)
    count=len(cases);scored=[r['score'] for r in progress['cases'] if r.get('score') is not None]
    fields=[r['field_accuracy'] for r in progress['cases'] if r.get('field_accuracy') is not None]
    summary={'scheduled_cases':count,'scored_cases':len(scored),'evaluation_coverage':len(scored)/count,
             'mean_data_score':sum(scored)/count if len(scored)==count else None,
             'field_evaluation_coverage':len(fields)/count,'mean_field_accuracy':sum(fields)/count if len(fields)==count else None,
             'mean_observed_field_accuracy':sum(fields)/len(fields) if fields else None,'cases':progress['cases']}
    primary=[r['primary_score'] for r in progress['cases']
             if r.get('primary_metric')=='value_overlap_accuracy' and r.get('primary_score') is not None]
    summary.update(primary_metric='value_overlap_accuracy', primary_scored_cases=len(primary),
                   primary_evaluation_coverage=len(primary)/count,
                   mean_primary_score=sum(primary)/count if len(primary)==count else None)
    progress.update(phase='complete',current_case=None);write(output/'progress.json',progress);write(output/'summary.json',summary)
    return summary
