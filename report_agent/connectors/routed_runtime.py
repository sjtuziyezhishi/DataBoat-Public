"""Compile an evaluator-only runtime fragment from pinned metadata, without SQL."""
import copy,hashlib,json,os,re,tempfile
from pathlib import Path
from .verified_remote_routes import VerifiedRemoteRoutes,_capture
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog


def publish_runtime(path,value):
    path=Path(path)
    data=json.dumps(value,ensure_ascii=False,indent=2).encode('utf8')
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    descriptor,temporary=tempfile.mkstemp(prefix='.runtime-',dir=path.parent)
    try:
        with os.fdopen(descriptor,'wb') as stream:
            stream.write(data);stream.flush();os.fsync(stream.fileno())
        os.link(temporary,path)
    finally:os.unlink(temporary)


def load_runtime_for_relocation(path):
    path=Path(path).resolve();runtime=json.loads(path.read_text(encoding='utf-8-sig'))
    resolve=lambda value:str((path.parent/value).resolve())
    transport=runtime['transport_config'];origin=path.parent
    if isinstance(transport,str):
        target=Path(resolve(transport));transport=json.loads(target.read_text(encoding='utf-8-sig'));origin=target.parent
    if not isinstance(transport,dict):raise ValueError('Invalid runtime transport configuration')
    if transport.get('credentials_file'):transport['credentials_file']=str((origin/transport['credentials_file']).resolve())
    runtime['transport_config']=transport
    for route in runtime.get('linked_namespace_resolutions',[]):
        if route.get('proof_file'):route['proof_file']=resolve(route['proof_file'])
    for route in runtime.get('remote_resource_routes',[]):
        for key in ('native_capture_file','linked_capture_file'):
            if route.get(key):route[key]=resolve(route[key])
    if runtime.get('code_path'):runtime['code_path']=resolve(runtime['code_path'])
    return runtime



def _same_registered_columns(existing, addition):
    """Compare complete registered interfaces; proof provenance may differ.

    Finer type metadata present in an older contract must agree. This does not
    infer missing lengths or rewrite the retained contract; the normal native+
    linked verifier independently checks the new captured route afterward.
    """
    old=existing.get('columns');new=addition.get('columns')
    if not isinstance(old,list) or not isinstance(new,list) or len(old)!=len(new):return False
    def kind(column):
        text=re.sub(r'\s+','',str(column.get('type','')).lower())
        if text=='integer':text='int'
        if text=='numeric':text='decimal'
        if text.startswith('numeric('):text='decimal'+text[len('numeric'):]
        if text=='decimal' and column.get('numeric_precision') is not None:
            p,s=column.get('numeric_precision'),column.get('numeric_scale')
            if type(p)is not int or type(s)is not int:return None
            text='decimal('+str(p)+','+str(s)+')'
        return text
    return all(isinstance(a,dict) and isinstance(b,dict)
        and a.get('name')==b.get('name')
        and type(a.get('ordinal_position'))is int
        and a['ordinal_position']==b.get('ordinal_position')
        and kind(a) is not None and kind(a)==kind(b) for a,b in zip(old,new))


def build_routed_runtime(runtime,*,native_capture_file,linked_capture_file,server,tables):
    if not isinstance(tables,list) or not 1<=len(tables)<=50 or any(not isinstance(t,str) or not t for t in tables):
        raise ValueError('One to fifty explicit source tables required')
    if len({t.casefold() for t in tables})!=len(tables):raise ValueError('Duplicate requested tables')
    native=Path(native_capture_file).resolve();linked=Path(linked_capture_file).resolve()
    nh=hashlib.sha256(native.read_bytes()).hexdigest();lh=hashlib.sha256(linked.read_bytes()).hexdigest()
    capture=_capture(native,nh,True)
    # Verification of the second capture/endpoint/type binding occurs through
    # the same route loader used by the actual execution transport below.
    known={r['TABLE_NAME'].casefold():r['TABLE_NAME'] for r in capture['rows']}
    if any(t.casefold() not in known for t in tables):raise ValueError('Requested table was not captured')
    output=copy.deepcopy(runtime);resources=output['registry_resources']
    routes=output.setdefault('remote_resource_routes',[])
    if not isinstance(resources,list) or not isinstance(routes,list):raise ValueError('Invalid runtime resource lists')
    def key(value):return tuple(value[k].casefold() for k in ('database','schema','table'))
    for requested in tables:
        table=known[requested.casefold()];columns=[]
        for row in capture['rows']:
            if row['TABLE_NAME']!=table:continue
            kind=row['DATA_TYPE']
            if kind.lower() in {'decimal','numeric'}:
                p,s=row.get('NUMERIC_PRECISION'),row.get('NUMERIC_SCALE')
                if type(p) is not int or type(s) is not int or not 1<=p<=38 or not 0<=s<=p:
                    raise ValueError('Captured numeric precision/scale is incomplete')
                kind=kind+'('+str(p)+','+str(s)+')'
            columns.append({'name':row['COLUMN_NAME'],'type':kind,'ordinal_position':row['ORDINAL_POSITION']})
        resource={'database':capture['database'],'schema':capture['schema'],'table':table,
                  'columns':columns,'source_sha256':nh,'provenance':'verified native+linked metadata'}
        route={k:resource[k] for k in ('database','schema','table')}
        route.update(server=server,native_capture_file=str(native),native_capture_sha256=nh,
                     linked_capture_file=str(linked),linked_capture_sha256=lh)
        for existing,addition in [(resources,resource),(routes,route)]:
            found=[r for r in existing if key(r)==key(addition)]
            if found and (len(found)!=1 or found[0]!=addition):
                if existing is not resources or len(found)!=1 or not _same_registered_columns(found[0],addition):
                    raise ValueError('Existing runtime resource/route collision')
                record={k:resource[k] for k in ('database','schema','table')}
                record.update(policy='complete_registered_interface_matches_new_route_capture_v1',
                    retained_resource_sha256=hashlib.sha256(json.dumps(found[0],sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest(),
                    native_capture_sha256=nh,linked_capture_sha256=lh,
                    complete_column_count=len(resource['columns']))
                reconciliations=output.setdefault('route_resource_reconciliations',[])
                if record not in reconciliations:reconciliations.append(record)
            if not found:existing.append(addition)
    VerifiedRemoteRoutes(routes,RegisteredNamespaceCatalog(resources))
    return output
