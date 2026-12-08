"""Closed original-source metadata capture; never execute workbook SQL.

Only a single physical dbo resource per static SELECT is supported. Source named
connection/profile correspondence is explicit administrator input; measured
namespace and full columns cannot establish business equivalence.
"""
import hashlib,ipaddress,json,os,re,tempfile
from pathlib import Path
import sqlglot
from sqlglot import exp
from report_agent.ingestion.finereport_xml import parse_finereport_xml
from report_agent.migration.source_metadata_contract import derive_source_contracts


def _hash(value):return hashlib.sha256(value).hexdigest()
def _fingerprint(obj):return _hash(json.dumps(obj,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode())
def _simple(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}',value):raise ValueError('Exact simple source metadata identifier required')
    return value


def _plan(raw,specs,kind='native_profile'):
    nodes=[n for n in parse_finereport_xml(raw).findall('./TableDataMap/TableData') if n.find('Query') is not None]
    names=[n.get('name') for n in nodes]
    if not nodes or len(names)!=len(set(names)) or set(specs)!=set(names) or len(nodes)>20:raise ValueError('Exact one-to-twenty source dataset bindings required')
    plans=[]
    for n in nodes:
        spec=specs[n.get('name')]
        fields={'connection_name','profile_id','database','expected_endpoint','expected_default_schema'}
        if kind=='linked_profile':fields|={'linked_server','local_database'}
        if not isinstance(spec,dict) or set(spec)!=fields:raise ValueError('Explicit original source profile/namespace binding required')
        if kind=='linked_profile':
            _simple(spec['local_database'])
            if not isinstance(spec['linked_server'],str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,127}',spec['linked_server']):raise ValueError('Exact linked source server required')
        if n.findtext('./Connection/DatabaseName')!=spec['connection_name']:raise ValueError('Original CPT connection mismatch')
        _simple(spec['database'])
        if not isinstance(spec['profile_id'],str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,79}',spec['profile_id']):raise ValueError('Stable original source profile ID required')
        try:ipaddress.ip_address(spec['expected_endpoint'])
        except (ValueError,TypeError):raise ValueError('Literal original source endpoint IP required') from None
        if spec['expected_default_schema']!='dbo' or not isinstance(spec['expected_endpoint'],str) or not spec['expected_endpoint']:raise ValueError('Pinned dbo namespace/endpoint required')
        query=''.join(n.find('Query').itertext());trees=sqlglot.parse(query,read='tsql')
        if len(trees)!=1 or not isinstance(trees[0],exp.Select):raise ValueError('One static original source SELECT required')
        t=trees[0];tables=list(t.find_all(exp.Table))
        if (len(tables)!=1 or any(isinstance(x,(exp.Join,exp.Subquery,exp.CTE,exp.Union,exp.Command,exp.DML,exp.DDL,exp.Into)) for x in t.walk())
            or any(not isinstance(p,(exp.Alias,exp.Column,exp.Star)) for p in t.expressions)):
            raise ValueError('Only statically provable single-resource source projection supported')
        table=tables[0]
        if not isinstance(table.this,exp.Identifier) or table.catalog or table.db and table.db.casefold()!='dbo':raise ValueError('Unknown original source namespace')
        _simple(table.name)
        plans.append({'dataset_name':n.get('name'),'sql':query,'table':table.name,'spec':spec})
    return plans


def _native_probes(job,base):
    from report_agent.connectors.profiles import load_profiles,resolve_profile
    from report_agent.connectors.profile_metadata import probe_profile_columns
    from report_agent.connectors.identity_policy import reject_admin_name,verify_reader_identity
    profiles=load_profiles((base/job['profiles_file']).resolve())
    def profile(spec):
        p=resolve_profile(profiles,spec['profile_id'])
        if p.database!=spec['database']:raise ValueError('Original source profile database mismatch')
        return p
    def namespace(spec):
        import pyodbc
        p=profile(spec);config=p.connection_config();reject_admin_name(config.user,mode=config.identity_mode)
        connection=pyodbc.connect(config.connection_string(),autocommit=True,readonly=True,timeout=15)
        try:
            connection.timeout=15;cursor=connection.cursor();flags=verify_reader_identity(cursor,mode=config.identity_mode)
            # Fixed scalar session metadata only, no caller-provided SQL.
            cursor.execute("SELECT TOP (1) DB_NAME() AS database_name, CONVERT(nvarchar(128),CONNECTIONPROPERTY('local_net_address')) AS endpoint, SCHEMA_NAME() AS default_schema")
            row=cursor.fetchone()
            if row is None or len(row)!=3:raise ValueError('Missing original source namespace metadata')
            return {'database':row[0],'endpoint':row[1],'default_schema':row[2],'profile_id':p.id,'connected':True,'permission_flags':flags,'database_modified':False}
        finally:connection.close()
    def columns(spec,tables,max_rows):return probe_profile_columns(profile(spec),tables,max_rows=max_rows)
    return namespace,columns


def _source_authority(job,base,plans):
    spec=job.get('source_authority')
    if not isinstance(spec,dict) or set(spec)!={'file','sha256','profile_id'}:raise ValueError('Original source authority roster required')
    raw=(base/spec['file']).read_bytes()
    if _hash(raw)!=spec['sha256']:raise ValueError('Original source authority fingerprint mismatch')
    data=json.loads(raw)
    if data.get('read_only_required') is not True or not isinstance(data.get('source'),str) or not data['source']:raise ValueError('Source authority must require read-only access')
    rows=[r for r in data.get('profiles',[]) if r.get('id')==spec['profile_id']]
    if len(rows)!=1:raise ValueError('Exact original source authority profile required')
    row=rows[0]
    if row.get('environment')!='u8' or type(row.get('port')) is not int or not 1<=row['port']<=65535:raise ValueError('Original U8 source authority required')
    for plan in plans:
        binding=plan['spec']
        if row.get('connection_name')!=binding['connection_name'].strip() or row.get('host')!=binding['expected_endpoint'] or row.get('database')!=binding['database']:raise ValueError('Source authority binding mismatch')
    return {'file_sha256':spec['sha256'],'source':data['source'],'read_only_required':True,
        'metadata':{k:row.get(k) for k in ['id','connection_name','environment','host','port','database','company']},
        'scope':'Original administrator source roster plus live approved linked address; no credentials copied.'}


def _linked_profile_probes(job,base):
    from report_agent.connectors.registered_native import RegisteredNativeReadonlyTransport
    from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog
    from report_agent.connectors.source_linked_schema import probe_linked_source_schema
    from report_agent.connectors.linked_columns import probe_linked_columns
    def transport(spec):return RegisteredNativeReadonlyTransport({'profiles_file':str((base/job['profiles_file']).resolve()),'profile_id':spec['profile_id'],'database':spec['local_database']},catalog=RegisteredNamespaceCatalog([]))
    def route(spec):return [{'server':spec['linked_server'],'database':spec['database'],'data_source':spec['expected_endpoint']}]
    def namespace(spec):
        t=transport(spec)
        try:r=probe_linked_source_schema(t,server=spec['linked_server'],database=spec['database'],table=next(p['table'] for p in job['_plans'] if p['spec'] is spec),approved_routes=route(spec))
        finally:t.close()
        identity=r['local_transport_identity']
        if identity.get('database')!=spec['local_database'] or identity.get('profile_id')!=spec['profile_id']:raise ValueError('Local linked transport identity mismatch')
        return {'connected':True,'database':spec['database'],'endpoint':r['route']['data_source'],'default_schema':r['resolved_schema'],
            'profile_id':spec['profile_id'],'source_schema_evidence':r,'local_transport_identity':identity,
            'scope':'Qualified remote metadata target, distinct from local transport database; unique visible source namespace only.'}
    def columns(spec,tables,max_rows):
        t=transport(spec)
        try:return probe_linked_columns(t,server=spec['linked_server'],database=spec['database'],tables=tables,approved_routes=route(spec),max_rows=max_rows)
        finally:t.close()
    return namespace,columns


def _capture_pinned_source_contracts(job,base,*,namespace_probe=None,columns_probe=None,record_attempt=None):
    """Return exact raw-query contracts and measured provenance, not row values.

    Injected probes exist for offline tests. Real execution exclusively uses the
    existing private native profile loader/restricted-reader metadata connector.
    """
    base=Path(base).resolve()
    required={'source_cpt','source_sha256','profiles_file','datasets'}
    if not isinstance(job,dict) or not required<=set(job) or set(job)-required-{'kind','source_authority'}:raise ValueError('Invalid source metadata capture job')
    kind=job.get('kind','native_profile')
    if kind not in {'native_profile','linked_profile'}:raise ValueError('Unknown original source capture kind')
    if kind=='native_profile' and 'source_authority' in job:raise ValueError('Source authority roster is only supported for linked source capture')
    raw=(base/job['source_cpt']).read_bytes()
    if _hash(raw)!=job['source_sha256']:raise ValueError('Original source CPT fingerprint mismatch')
    plans=_plan(raw,job['datasets'],kind) # Validate every original SQL before any probe.
    authority=_source_authority(job,base,plans) if kind=='linked_profile' else None
    if (namespace_probe is None)!=(columns_probe is None):raise ValueError('Both closed metadata probes required')
    if namespace_probe is None:
        namespace_probe,columns_probe=(_linked_profile_probes({**job,'_plans':plans},base) if kind=='linked_profile' else _native_probes(job,base))
    captures={};bindings=[];records=0
    record_attempt=record_attempt or (lambda event:None)
    for plan in plans:
        spec=plan['spec']
        record_attempt({'stage':'namespace_request','dataset_name':plan['dataset_name'],'profile_id':spec['profile_id'],'table':plan['table']})
        namespace=namespace_probe(spec)
        record_attempt({'stage':'namespace_response','dataset_name':plan['dataset_name'],'receipt':namespace})
        if (not isinstance(namespace,dict) or namespace.get('connected') is not True or
            any(namespace.get(k)!=spec[v] for k,v in [('database','database'),('endpoint','expected_endpoint'),('default_schema','expected_default_schema'),('profile_id','profile_id')])):
            raise ValueError('Original source namespace/profile identity mismatch')
        record_attempt({'stage':'columns_request','dataset_name':plan['dataset_name'],'tables':[plan['table']],'max_rows':5000})
        receipt=columns_probe(spec,[plan['table']],5000)
        record_attempt({'stage':'columns_response','dataset_name':plan['dataset_name'],'receipt':receipt})
        parent=receipt.get('capture_sha256');payload={k:v for k,v in receipt.items() if k!='capture_sha256'}
        if parent!=_fingerprint(payload) or receipt.get('complete') is not True or receipt.get('database')!=spec['database'] or receipt.get('schema')!='dbo' or receipt.get('tables')!=[plan['table']]:raise ValueError('Incomplete or modified source metadata capture')
        identity=receipt.get('identity',{})
        if kind=='linked_profile':
            if (identity.get('database')!=spec['local_database'] or identity.get('profile_id')!=spec['profile_id'] or identity.get('connected') is not True
                or receipt.get('server')!=spec['linked_server'] or receipt.get('route',{}).get('data_source')!=spec['expected_endpoint']):raise ValueError('Qualified source metadata or local transport identity mismatch')
        elif any(identity.get(k)!=namespace.get(k) for k in ['database','endpoint','profile_id']) or identity.get('connected') is not True:raise ValueError('Source metadata namespace changed during capture')
        rows=receipt.get('rows');seen=set();ordinals=set()
        if not isinstance(rows,list) or not rows or records+len(rows)>5000:raise ValueError('Complete source metadata record budget exceeded')
        for row in rows:
            if (not isinstance(row,dict) or row.get('TABLE_NAME')!=plan['table'] or not isinstance(row.get('COLUMN_NAME'),str) or not row['COLUMN_NAME']
                or not isinstance(row.get('DATA_TYPE'),str) or not row['DATA_TYPE'] or type(row.get('ORDINAL_POSITION')) is not int or row['ORDINAL_POSITION']<=0
                or row['COLUMN_NAME'].casefold() in seen or row['ORDINAL_POSITION'] in ordinals):raise ValueError('Invalid or duplicate complete source column metadata')
            seen.add(row['COLUMN_NAME'].casefold());ordinals.add(row['ORDINAL_POSITION'])
        after=namespace_probe(spec)
        record_attempt({'stage':'namespace_after_response','dataset_name':plan['dataset_name'],'receipt':after})
        if after!=namespace:raise ValueError('Original source namespace changed around metadata capture')
        records+=len(rows)
        measured={**payload,'rows':sorted(rows,key=lambda x:x['ORDINAL_POSITION']),'state':'measured','server':spec.get('linked_server',namespace['endpoint']),
            'namespace_receipt':namespace,'parent_capture_sha256':parent,'source_connection_name':spec['connection_name']}
        measured['capture_sha256']=_fingerprint(measured)
        captures[plan['dataset_name']]={'connection_name':spec['connection_name'],'database':spec['database'],'server':spec.get('linked_server',namespace['endpoint']),'receipt':measured}
        bindings.append({'dataset_name':plan['dataset_name'],'original_connection_name':spec['connection_name'],'profile_id':spec['profile_id'],
            'database':spec['database'],'endpoint':namespace['endpoint'],'linked_server':spec.get('linked_server'),'local_transport_database':spec.get('local_database'),'resolved_schema':'dbo','physical_table':plan['table'],
            'original_xml_query_sha256':_hash(plan['sql'].encode()),'normalized_ingestion_query_sha256':_hash(plan['sql'].strip().encode()),
            'normalization_scope':'Whitespace stripping only; contracts remain pinned to exact original XML Query text.',
            'profile_correspondence_scope':'Explicit administrator original-connection binding plus current measured profile namespace; no historical FineReport session equivalence claimed.'})
    contracts=derive_source_contracts(raw,captures)
    return {'state':'source_static_output_contract_measured','source_cpt_sha256':_hash(raw),'profiles_file_sha256':_hash((base/job['profiles_file']).read_bytes()),
        'kind':kind,'source_authority':authority,'contracts':contracts,'bindings':bindings,'captures':{name:spec['receipt'] for name,spec in captures.items()},
        'limits':{'tables':20,'schema_records':5000,'max_tables_per_dataset':1},'schema_records':records,
        'business_rows_read':0,'source_workbook_sql_executed':False,'database_modified':False,'business_equivalence_verified':False,'human_approved':False}


def capture_source_contracts(job,base,*,namespace_probe=None,columns_probe=None,record_attempt=None):
    """Execute only pinned metadata snapshots and reject changed source inputs.

    Native profile loaders receive private ephemeral copies of the exact bytes
    hashed before any loader/probe. Snapshot bytes are never result artifacts or
    model inputs. Credentials remain opaque references handled by the connector.
    Both original files and loader snapshots must still equal those bytes before
    a verified contract can be returned.
    """
    required={'source_cpt','source_sha256','profiles_file','datasets'}
    if not isinstance(job,dict) or not required<=set(job) or set(job)-required-{'kind','source_authority'}:raise ValueError('Invalid source metadata capture job')
    base=Path(base).resolve()
    originals={'source_cpt':(base/job['source_cpt']).resolve(),'profiles_file':(base/job['profiles_file']).resolve()}
    authority=job.get('source_authority')
    if authority is not None:
        if not isinstance(authority,dict) or set(authority)!={'file','sha256','profile_id'}:raise ValueError('Original source authority roster required')
        originals['source_authority']=(base/authority['file']).resolve()
    def bounded_read(path):
        with path.open('rb') as stream:data=stream.read(64*1024*1024+1)
        if len(data)>64*1024*1024:raise ValueError('Source metadata byte budget exceeded')
        return data
    snapshots={key:bounded_read(path) for key,path in originals.items()}
    with tempfile.TemporaryDirectory(prefix='source-contract-metadata-') as directory:
        pinned=dict(job);temporary={}
        for key,data in snapshots.items():
            path=Path(directory)/(key+'.snapshot')
            path.write_bytes(data);os.chmod(path,0o600);temporary[key]=path
            if key=='source_authority':pinned[key]={**authority,'file':str(path)}
            else:pinned[key]=str(path)
        result=_capture_pinned_source_contracts(pinned,base,namespace_probe=namespace_probe,columns_probe=columns_probe,record_attempt=record_attempt)
        for key,data in snapshots.items():
            try:unchanged=bounded_read(originals[key])==data and bounded_read(temporary[key])==data
            except (OSError,ValueError):unchanged=False
            if not unchanged:raise ValueError('Source metadata changed during capture')
        result['input_snapshots']={key:{'sha256':_hash(data),'bytes':len(data),'loader_used_pinned_snapshot':True,'original_unchanged_after_capture':True} for key,data in snapshots.items()}
        return result
