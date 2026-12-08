"""Frozen U9 physical catalog -> native import, without a live connector.

No SQL, HTTP, credentials, business samples or inferred constraints are accepted.
This is a catalog consistency adapter, not proof of current database state.
"""
import hashlib
import json
import uuid


def native_catalog_input(index, snapshot, table_refs):
    source_hash=index.source_hashes.get('u9')
    if (not source_hash or index.config.get('origin')!='live-u9-catalog'
            or snapshot.get('origin')!='live-u9-catalog'):
        raise ValueError('captured live U9 catalog required')
    snapshot_digest=hashlib.sha256(json.dumps(snapshot,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    if snapshot_digest!=source_hash or index.config.get('live_schema_hash',source_hash)!=source_hash:
        raise ValueError('snapshot content differs from frozen physical catalog version')
    selected=tuple(sorted(table_refs))
    if not selected or len(set(selected))!=len(selected):
        raise ValueError('explicit unique table scope required')
    known={r.ref_id:r for r in index.records if r.source=='u9'}
    if any(ref not in known or known[ref].parent_ref or not ref.startswith('schema:u9:table:') for ref in selected):
        raise ValueError('unknown physical table scope')
    retained={ref:r for ref,r in known.items() if ref in selected or r.parent_ref in selected}
    if any(r.source_hash!=source_hash for r in retained.values()):
        raise ValueError('mixed source versions')
    namespace='m1-u9-frozen-'+source_hash[:12]
    identity=lambda value:str(uuid.uuid5(uuid.NAMESPACE_URL,namespace+':'+value))
    rows={}
    for row in snapshot.get('rows',[]):
        table_ref='schema:u9:table:'+row['schema_name']+'.'+row['table_name']
        if table_ref not in selected:continue
        ref='schema:u9:column:'+row['schema_name']+'.'+row['table_name']+'.'+row['column_name']
        if ref not in retained or ref in rows or not row.get('data_type') or type(row.get('is_nullable')) is not bool:
            raise ValueError('unknown, duplicate or incomplete physical column')
        rows[ref]=row
    required={ref for ref,r in retained.items() if r.parent_ref}
    if set(rows)!=required:raise ValueError('physical table fields are incomplete')
    schemas={};columns={}
    for table_ref in selected:
        members=sorted((ref for ref in rows if retained[ref].parent_ref==table_ref),key=lambda ref:rows[ref]['ordinal'])
        if not members:raise ValueError('empty physical table')
        first=rows[members[0]];schema=first['schema_name'];name=first['table_name']
        table={'id':identity(table_ref),'name':name,'type':'view' if first.get('object_type','').strip()=='V' else 'base table','columns':[]}
        for ref in members:
            row=rows[ref];cid=identity(ref);columns[cid]=ref
            table['columns'].append({'id':cid,'name':row['column_name'],'type':row['data_type'],'is_nullable':row['is_nullable']})
        schemas.setdefault(schema,[]).append(table)
    database={'id':identity('database'),'dialect':'tsql','schemas':[
        {'id':identity('schema:'+name),'name':name,'database_name':namespace,'tables':tables}
        for name,tables in sorted(schemas.items())]}
    document={'data_layer':{'databases':[database]}}
    return {'document':document,'database_name':namespace,'bindings':columns,
            'source_index_hash':index.index_hash,'source_catalog_hash':source_hash,
            'snapshot_content_sha256':snapshot_digest,'selected_table_refs':list(selected),
            'selected_column_count':len(columns),'enterprise_database_accessed':False,
            'live_sampling_enabled':False,'semantics':'none; real upstream compilation required',
            'source_binding_policy':'exact frozen table/column names; snapshot freshness not certified'}
