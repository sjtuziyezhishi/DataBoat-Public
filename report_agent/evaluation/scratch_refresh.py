"""Fresh bounded evaluator snapshots through existing company read-only gates.

Recipes are pinned administrator-owned private files, never model output. Native
and original linked inputs retain their exact registered physical identities.
Per-input count/data/data/count brackets prove completeness and observed multiset
stability; they do not claim a transactionally frozen multi-table company state.
"""
from collections import defaultdict
from dataclasses import replace
from datetime import date
import hashlib
import json
from pathlib import Path
import re

from report_agent.connectors.profiles import load_profiles, resolve_profile
from report_agent.connectors.profile_metadata import probe_profile_columns
from report_agent.connectors.linked_columns import probe_linked_columns
from report_agent.connectors.source_context import probe_source_context, probe_source_session_options
from report_agent.connectors.verified_remote_routes import _capture
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog
from .registered_broker import bind_scalars
from report_agent.connectors.registered_native import RegisteredNativeReadonlyTransport
from .scratch_linked_source import OriginalLinkedSnapshotSource
from .scratch_snapshots import compile_snapshot, column_type, column_identifier, identifier
from .scratch_jobs import _prepare_snapshots


def _sha(raw): return hashlib.sha256(raw).hexdigest()
def _json(value): return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def _pinned(path, digest):
    path=Path(path)
    if path.is_symlink() or not path.is_file():raise ValueError('Pinned regular private recipe input required')
    raw=path.read_bytes()
    if _sha(raw)!=digest:raise ValueError('Refresh recipe/artifact fingerprint mismatch')
    return raw


def _save(path,value):
    raw=_json(value)
    with path.open('xb') as file:file.write(raw)
    path.chmod(0o600)
    return _sha(raw)


def _type(row):
    kind=row['DATA_TYPE'].lower()
    if kind in ('nvarchar','varchar','char','varbinary'):
        width=row['CHARACTER_MAXIMUM_LENGTH'];kind+='('+('max' if width==-1 else str(width))+')'
    elif kind in ('decimal','numeric'):kind='decimal('+str(row['NUMERIC_PRECISION'])+','+str(row['NUMERIC_SCALE'])+')'
    elif kind=='float':
        if row['NUMERIC_PRECISION']!=53:raise ValueError('Only exact IEEE53 snapshot transport supported')
        kind='float(53)'
    elif kind=='datetime2':kind='datetime2('+str(row['DATETIME_PRECISION'])+')'
    column={'name':row['COLUMN_NAME'],'sql_type':kind,'nullable':row['IS_NULLABLE']=='YES'}
    if kind.startswith(('nvarchar(','varchar(','char(')):column['collation']=row['COLLATION_NAME']
    column_identifier(column['name']);column_type(column)
    return column


def _resources(capture):
    groups=defaultdict(list)
    for row in capture['rows']:groups[row['TABLE_NAME']].append(row)
    resources=[]
    for name,rows in groups.items():
        if [r['ORDINAL_POSITION'] for r in rows]!=list(range(1,len(rows)+1)):
            raise ValueError('Complete physical field closure required')
        resources.append({'database':capture['database'],'schema':capture['schema'],'table':name,
            'columns':[{'name':r['COLUMN_NAME'],'type':r['DATA_TYPE']} for r in rows],
            'source_sha256':capture['capture_sha256'],'provenance':'pinned complete source metadata'})
    return resources


def refresh_scratch_inputs(recipe_file, recipe_sha256, output, *, parameters, source_binding):
    """Capture independently fresh input packets and source session observations.

    Returns a private replay manifest. No scratch programme, candidate/reference
    comparison, company write, service launch or credential export occurs here.
    """
    recipe_file=Path(recipe_file);recipe=json.loads(_pinned(recipe_file,recipe_sha256));base=recipe_file.parent
    if recipe.get('schema_version')!=1 or not isinstance(recipe.get('sources'),list) or not 1<=len(recipe['sources'])<=20:
        raise ValueError('Bounded private refresh recipe version1 required')
    if not isinstance(parameters,dict) or not isinstance(source_binding,dict):raise ValueError('Explicit source parameters/binding required')
    for key in ('source_cpt_sha256','source_query_sha256'):
        if not isinstance(source_binding.get(key),str) or not re.fullmatch('[a-f0-9]{64}',source_binding[key]):
            raise ValueError('Original CPT/query fingerprint binding required')
    if not isinstance(source_binding.get('dataset'),str) or not source_binding['dataset']:raise ValueError('Original dataset binding required')
    runtime=json.loads(_pinned(base/recipe['runtime_file'],recipe['runtime_sha256']))
    if runtime.get('transport_kind')!='registered_native_odbc':raise ValueError('Existing registered native source transport required for exact typed snapshots')
    tc=runtime['transport_config'];captures={};metadata_records=0
    if not isinstance(recipe.get('captures'),dict) or not 1<=len(recipe['captures'])<=20:raise ValueError('Finite pinned metadata capture set required')
    for key,record in recipe['captures'].items():
        if record.get('kind') not in ('native','original_linked'):raise ValueError('Unknown snapshot capture kind')
        capture=_capture(base/record['file'],record['sha256'],record['kind']=='native')
        metadata_records+=len(capture['rows'])
        if metadata_records>5000:raise ValueError('Unchanged5000 schema record budget exceeded')
        captures[key]=capture
    native=[c for k,c in captures.items() if recipe['captures'][k]['kind']=='native']
    if len(native)!=1 or native[0]['database']!=tc['database']:raise ValueError('One exact source native capture required')
    native=native[0]
    transport=RegisteredNativeReadonlyTransport(tc,catalog=RegisteredNamespaceCatalog(_resources(native)))
    out=Path(output);out.mkdir(mode=0o700,parents=True,exist_ok=False)
    receipts=[];packets={};fresh={};files={}
    try:
        context=probe_source_context(transport,database=tc['database'],expected_address=runtime['expected_address'])
        options=probe_source_session_options(transport,database=tc['database'],expected_address=runtime['expected_address'])
        context_sha=_save(out/'source-context.json',context);options_sha=_save(out/'source-options.json',options)
        for key,baseline in captures.items():
            record=recipe['captures'][key]
            if record['kind']=='native':
                profile=replace(resolve_profile(load_profiles(tc['profiles_file']),tc['profile_id']),database=tc['database'])
                current=probe_profile_columns(profile,baseline['tables'],max_rows=5000,include_storage=True)
                if (current['identity'].get('endpoint')!=runtime['expected_address']
                        or current['identity'].get('profile_id')!=tc['profile_id']):raise ValueError('Fresh native metadata source identity differs')
                packet={'state':'measured','capture':current,'database_modified':False}
            else:
                route=baseline['route']
                current=probe_linked_columns(transport,server=baseline['server'],database=baseline['database'],tables=baseline['tables'],
                    approved_routes=[{'server':baseline['server'],'database':baseline['database'],'data_source':route['data_source']}],max_rows=5000,include_storage=True)
                packet=current
            if current['rows']!=baseline['rows'] or current['database']!=baseline['database'] or current['schema']!=baseline['schema']:
                raise ValueError('Fresh physical metadata differs from pinned recipe closure')
            file=out/('metadata-'+identifier(key)[1:-1]+'.json');sha=_save(file,packet)
            fresh[key]=current;files[key]=(file,sha)
        # Rebuild the ordinary gate from the newly verified complete native capture.
        transport.catalog=RegisteredNamespaceCatalog(_resources(next(c for k,c in fresh.items() if recipe['captures'][k]['kind']=='native')))
        for index,item in enumerate(recipe['sources'],1):
            source_id=item['id'];identifier(source_id);identifier(item['table'])
            if source_id in packets:raise ValueError('Duplicate refresh source ID')
            cap=item.get('max_rows',2000)
            if type(cap) is not int or not 1<=cap<=2000:raise ValueError('Unchanged finite per-source row budget required')
            capture=fresh[item['capture']];record=recipe['captures'][item['capture']]
            metadata=[r for r in capture['rows'] if r['TABLE_NAME'].casefold()==item['source_table'].casefold()]
            if not metadata:raise ValueError('Source table not completely captured')
            if item.get('columns') is not None:
                names=item['columns']
                if not isinstance(names,list) or not names or len({n.casefold() for n in names})!=len(names):raise ValueError('Explicit unique required fields needed')
                selected=[]
                for name in names:
                    matches=[r for r in metadata if r['COLUMN_NAME'].casefold()==name.casefold()]
                    if len(matches)!=1:raise ValueError('Required source field not captured')
                    selected.append(matches[0])
                metadata=selected
            columns=[_type(row) for row in metadata];expressions=[]
            for column in columns:
                name=column_identifier(column['name']);expr='x.'+name
                if column['sql_type'].startswith(('varchar(','char(')):expr='CONVERT(varbinary(max),'+expr+')'
                expressions.append(expr+' AS '+name)
            if record['kind']=='native':
                source='dbo.['+metadata[0]['TABLE_NAME']+']';fetch=transport.fetch
            else:
                source='['+capture['server']+'].['+capture['database']+'].[dbo].['+metadata[0]['TABLE_NAME']+']'
                file,sha=files[item['capture']]
                linked=OriginalLinkedSnapshotSource(transport,capture_file=file,capture_sha256=sha,server=capture['server'],database=capture['database'])
                fetch=linked.fetch
            predicate=bind_scalars(item.get('predicate',''),parameters)
            membership=item.get('membership_from')
            if membership:
                if predicate:raise ValueError('Membership closure and raw predicate cannot be mixed')
                parent=packets.get(membership['source'])
                if parent is None:raise ValueError('Membership must derive from an earlier pinned snapshot')
                matches=[(i,c) for i,c in enumerate(parent['columns']) if c['name']==membership['column']]
                if len(matches)!=1 or not re.fullmatch(r'varchar\(([1-9][0-9]*)\)',matches[0][1]['sql_type']):raise ValueError('Exact bounded varchar membership source required')
                pos,column=matches[0];values=sorted({row[pos] for row in parent['rows'] if row[pos] is not None})
                name=column_identifier(membership['target_column'])
                predicate=('x.'+name+' IN ('+','.join('CONVERT('+column['sql_type']+',0x'+value+')' for value in values)+')') if values else '1=0'
            suffix=' FROM '+source+' AS x'+(' WHERE '+predicate if predicate else '')
            query='SELECT TOP ('+str(cap+1)+') '+','.join(expressions)+suffix
            count='SELECT TOP (1) COUNT_BIG(*) AS row_count'+suffix
            if len(query.encode('utf8'))>256*1024:raise ValueError('Finite source snapshot query length exceeded')
            before=fetch(count,1)[0]['row_count']
            if type(before) is not int or not 0<=before<=cap:raise ValueError('Complete scoped snapshot exceeds fixed row budget')
            def read_rows():
                rows=fetch(query,cap+1);result=[]
                for row in rows:
                    values=[]
                    for column in columns:
                        value=row[column['name']];kind=column['sql_type']
                        if value is not None:
                            if kind.startswith(('varchar(','char(','varbinary(')):
                                if not isinstance(value,bytes):raise ValueError('Exact physical byte transport required')
                                value=value.hex().upper()
                            elif kind=='float(53)':
                                if not isinstance(value,float):raise ValueError('Exact native IEEE float transport required')
                                value=value.hex()
                            elif kind=='date':value=value.isoformat()
                            elif kind.startswith('decimal('):value=str(value)
                            elif kind.startswith('datetime2('):raise ValueError('Lossless datetime2 source serializer is not configured')
                        values.append(value)
                    result.append(values)
                return result
            rows=read_rows();again=read_rows();after=fetch(count,1)[0]['row_count']
            canonical=lambda value:sorted(_json(row) for row in value)
            if before!=after or len(rows)!=before or canonical(rows)!=canonical(again):raise ValueError('Input snapshot bracket incomplete or unstable')
            packet={'source_id':source_id,'context':{'identity':context['identity'],'source_binding':source_binding,
                'parameters':parameters,'recipe_sha256':recipe_sha256,'source_context_sha256':context_sha,'source_options_sha256':options_sha,
                'query_sha256':_sha(query.encode()),'count_query_sha256':_sha(count.encode()),'metadata_sha256':files[item['capture']][1]},
                'columns':columns,'rows':rows,'complete':True,'truncated':False,'exact_row_count':len(rows)}
            raw=_json(packet);sha=_sha(raw)
            compile_snapshot(raw,expected_sha256=sha,source_id=source_id,context=packet['context'],table=item['table'],max_rows=cap)
            file=out/('snapshot-'+source_id+'.json');file.write_bytes(raw);file.chmod(0o600);packets[source_id]=packet
            receipts.append({'file':str(file.absolute()),'sha256':sha,'table':item['table'],'max_rows':cap,
                'source_id':source_id,'row_count':len(rows),'field_count':len(columns),'query':query,'query_sha256':_sha(query.encode()),
                'count_query':count,'count_query_sha256':_sha(count.encode()),'count_before':before,'count_after':after,'stable_multiset_bracket':True})
        plans=[compile_snapshot(Path(r['file']).read_bytes(),expected_sha256=r['sha256'],source_id=r['source_id'],context=packets[r['source_id']]['context'],table=r['table'],max_rows=r['max_rows']) for r in receipts]
        _prepare_snapshots(plans)
        after_context=probe_source_context(transport,database=tc['database'],expected_address=runtime['expected_address'])
        after_options=probe_source_session_options(transport,database=tc['database'],expected_address=runtime['expected_address'])
        if after_options['context']!=options['context']:raise ValueError('Observed source session settings changed during capture')
        _save(out/'source-context-after.json',after_context);_save(out/'source-options-after.json',after_options)
        result={'state':'fresh_scoped_inputs_captured','recipe_sha256':recipe_sha256,'source_binding':source_binding,
            'parameters_sha256':_sha(_json(parameters)),'snapshots':receipts,'source_context_file':str((out/'source-context.json').absolute()),
            'source_context_sha256':context_sha,'source_options_file':str((out/'source-options.json').absolute()),'source_options_sha256':options_sha,
            'database_modified':False,'source_data_snapshot_consistency_verified':False,'source_equivalence_verified':False,
            'source_order_semantics_verified':False,'comparison_authorized':False,'benchmark_score':None}
        _save(out/'manifest.json',result);return result
    except Exception as error:
        _save(out/'failure.json',{'state':'refresh_failed','error_type':type(error).__name__,'completed_snapshots':receipts,
            'database_modified':False,'comparison_authorized':False,'benchmark_score':None})
        raise
    finally:transport.close()
