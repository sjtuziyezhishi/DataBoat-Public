import hashlib,json
import pytest
import sqlglot
from report_agent.connectors.verified_remote_routes import VerifiedRemoteRoutes
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog


def setup(tmp_path,physical='int',declared=None):
    rows=[{'TABLE_NAME':'items','COLUMN_NAME':'id','DATA_TYPE':physical,'ORDINAL_POSITION':1,'NUMERIC_PRECISION':10,'NUMERIC_SCALE':0}]
    native={'complete':True,'database':'supplier','schema':'dbo','tables':['items'],
            'identity':{'endpoint':'192.0.2.1'},'rows':rows}
    linked={**native,'server':'datacenter','route':{'name':'datacenter','data_source':'192.0.2.1'}}
    def save(name,capture,wrapped=False):
        capture=dict(capture);capture['capture_sha256']=hashlib.sha256(json.dumps(capture,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
        p=tmp_path/name;p.write_text(json.dumps({'state':'measured','capture':capture} if wrapped else {'state':'measured',**capture}))
        # Linked state is part of the capture fingerprint.
        if not wrapped:
            v=json.loads(p.read_text());v.pop('capture_sha256');v['capture_sha256']=hashlib.sha256(json.dumps(v,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest();p.write_text(json.dumps(v))
        return str(p),hashlib.sha256(p.read_bytes()).hexdigest()
    n,nh=save('native.json',native,True);l,lh=save('linked.json',linked)
    route={'server':'datacenter','database':'supplier','schema':'dbo','table':'items',
           'native_capture_file':n,'native_capture_sha256':nh,'linked_capture_file':l,'linked_capture_sha256':lh}
    catalog=RegisteredNamespaceCatalog([{'database':'supplier','schema':'dbo','table':'items',
        'columns':[{'name':'id','type':declared or physical}],'source_sha256':nh,'provenance':'synthetic'}])
    return route,catalog


def test_only_verified_physical_table_is_routed_and_aliases_stay(tmp_path):
    route,catalog=setup(tmp_path);r=VerifiedRemoteRoutes([route],catalog)
    sql=r.rewrite('WITH x AS (SELECT id FROM supplier.dbo.items) SELECT TOP(2) id FROM x','warehouse')
    assert '[datacenter].[supplier].[dbo].[items]' in sql
    tree=sqlglot.parse_one(sql,read='tsql');assert tree.expressions[0].name=='id'
    assert r.uses_remote('SELECT TOP(1) id FROM supplier.dbo.items','warehouse')
    assert not r.uses_remote('SELECT TOP(1) DB_NAME()','warehouse')
    r.verify_inventory([{'server_id':1,'name':'datacenter','data_source':'192.0.2.1'}])
    with pytest.raises(ValueError):r.verify_inventory([{'server_id':1,'name':'datacenter','data_source':'unexpected'}])


def test_explicit_single_remote_query_keeps_functions_at_target(tmp_path):
    route,catalog=setup(tmp_path);routes=VerifiedRemoteRoutes([route],catalog)
    sql=routes.rewrite_pushdown("SELECT TOP (2) id,TRY_CONVERT(datetime2(7),'2026-01-01',126) AS d FROM supplier.dbo.items",'warehouse')
    assert 'OPENQUERY([datacenter]' in sql
    assert 'TRY_CONVERT' in sql and '[supplier].[dbo].[items]' in sql
    for invalid in ["SELECT TOP (1) id FROM other.dbo.items",'DELETE FROM supplier.dbo.items',
                    "SELECT TOP (1) N'\u4e2d' AS name FROM supplier.dbo.items",
                    "SELECT TOP (1) '"+'a'*8000+"' AS text FROM supplier.dbo.items"]:
        with pytest.raises(ValueError):routes.rewrite_pushdown(invalid,'warehouse')


def test_tampered_proof_and_duplicate_routes_fail(tmp_path):
    route,catalog=setup(tmp_path)
    with pytest.raises(ValueError):VerifiedRemoteRoutes([route,route],catalog)
    p=__import__('pathlib').Path(route['linked_capture_file']);p.write_text('{}')
    with pytest.raises(ValueError):VerifiedRemoteRoutes([route],catalog)


def test_same_names_with_wrong_registered_type_cannot_route(tmp_path):
    route,_=setup(tmp_path)
    wrong=RegisteredNamespaceCatalog([{'database':'supplier','schema':'dbo','table':'items',
        'columns':[{'name':'id','type':'nvarchar'}],'source_sha256':'a'*64,'provenance':'synthetic'}])
    with pytest.raises(ValueError,match='types'):VerifiedRemoteRoutes([route],wrong)


@pytest.mark.parametrize('declared',['decimal(10,0)','decimal(10,2)'])
def test_numeric_route_precision_is_bound_when_declared(tmp_path,declared):
    route,catalog=setup(tmp_path,physical='decimal',declared=declared)
    if declared=='decimal(10,0)':VerifiedRemoteRoutes([route],catalog)
    else:
        with pytest.raises(ValueError,match='precision'):VerifiedRemoteRoutes([route],catalog)


def test_runtime_compiler_is_repeatable_and_does_not_mutate_base(tmp_path):
    from report_agent.connectors.routed_runtime import build_routed_runtime
    route,_=setup(tmp_path);base={'registry_resources':[],'expected_address':'fixture','other':{'keep':1}}
    def build(value,tables=['items']):
        return build_routed_runtime(value,native_capture_file=route['native_capture_file'],
            linked_capture_file=route['linked_capture_file'],server='datacenter',tables=tables)
    result=build(base)
    assert not base['registry_resources'] and 'remote_resource_routes' not in base
    assert result['other']==base['other'] and result['registry_resources'][0]['table']=='items'
    assert build(result)==result
    with pytest.raises(ValueError):build(base,['uncaptured'])
    result['registry_resources'][0]['columns'][0]['type']='nvarchar'
    with pytest.raises(ValueError,match='collision'):build(result)


def test_runtime_publication_never_leaves_partial_or_overwrites(tmp_path,monkeypatch):
    from report_agent.connectors.routed_runtime import publish_runtime
    target=tmp_path/'runtime.json'
    import os
    original=os.link
    def fail(*a):raise OSError('synthetic interrupted publish')
    with monkeypatch.context() as m:
        m.setattr(os,'link',fail)
        with pytest.raises(OSError):publish_runtime(target,{'ok':True})
    assert not target.exists() and not list(tmp_path.iterdir())
    publish_runtime(target,{'ok':True})
    with pytest.raises(FileExistsError):publish_runtime(target,{'ok':False})
    assert json.loads(target.read_text())=={'ok':True}


def test_runtime_relocation_resolves_only_known_file_references(tmp_path):
    from report_agent.connectors.routed_runtime import load_runtime_for_relocation
    folder=tmp_path/'old';folder.mkdir();(folder/'transport.json').write_text(json.dumps({'credentials_file':'auth.json','database':'warehouse'}))
    p=folder/'runtime.json';p.write_text(json.dumps({'transport_config':'transport.json',
        'linked_namespace_resolutions':[{'proof_file':'proof.json'}],'registry_resources':[],'label':'unchanged'}))
    value=load_runtime_for_relocation(p)
    assert value['transport_config']['credentials_file']==str((folder/'auth.json').resolve())
    assert value['linked_namespace_resolutions'][0]['proof_file']==str((folder/'proof.json').resolve())
    assert value['label']=='unchanged'
    assert json.loads(p.read_text())['transport_config']=='transport.json'


@pytest.mark.parametrize('endpoint',['192.0.2.1','changed'])
def test_transport_checks_live_route_before_remote_data_and_keeps_gate(tmp_path,endpoint):
    from report_agent.connectors.registered_finereport import RegisteredFineReportReadonlyTransport
    route,catalog=setup(tmp_path)
    t=RegisteredFineReportReadonlyTransport({'base_url':'http://127.0.0.1:1/decision',
        'connection_name':'fixture','database':'warehouse'},catalog=catalog,remote_routes=[route]);calls=[]
    def packet(names,rows):return {'data':{'columns':[{'columnName':n} for n in names],'rows':rows}}
    def preview(sql,limit):
        calls.append(sql)
        if 'DB_NAME()' in sql:return packet(['current_database'],[['warehouse']])
        if 'sys.servers' in sql:return packet(['server_id','name','data_source','catalog'],[['1','datacenter','1'+endpoint,'0']])
        assert '[datacenter].[supplier].[dbo].[items]' in sql
        return packet(['id'],[['1']])
    t._preview=preview
    if endpoint=='changed':
        with pytest.raises(ValueError,match='Live linked route'):t.fetch('SELECT TOP(1) id FROM supplier.dbo.items',1)
        assert len(calls)==2
    else:
        assert t.fetch('SELECT TOP(1) id FROM supplier.dbo.items',1)==[{'id':'1'}]
        assert len(calls)==3
    before=len(calls)
    with pytest.raises(ValueError):t.fetch('DELETE FROM supplier.dbo.items',1)
    assert len(calls)==before


def test_existing_full_interface_can_add_route_without_replacing_provenance(tmp_path):
    from report_agent.connectors.routed_runtime import build_routed_runtime
    import copy
    route,_=setup(tmp_path)
    existing={'database':'supplier','schema':'dbo','table':'items','source_sha256':'a'*64,
        'provenance':'earlier complete registered metadata','columns':[{'name':'id','type':'int','ordinal_position':1,'numeric_precision':10,'numeric_scale':0}]}
    base={'registry_resources':[existing],'remote_resource_routes':[],'unrelated':{'keep':True}}
    prior=copy.deepcopy(base)
    def build(value):return build_routed_runtime(value,native_capture_file=route['native_capture_file'],linked_capture_file=route['linked_capture_file'],server='datacenter',tables=['items'])
    output=build(base)
    assert base==prior and output['registry_resources']==[existing]
    assert output['remote_resource_routes']==[route]
    assert output['route_resource_reconciliations'][0]['complete_column_count']==1
    assert output['unrelated']==base['unrelated'] and build(output)==output
    for change in [{'name':'different'},{'type':'nvarchar'},{'ordinal_position':2}]:
        bad=copy.deepcopy(base);bad['registry_resources'][0]['columns'][0].update(change)
        with pytest.raises(ValueError,match='collision'):build(bad)
    bad=copy.deepcopy(base);bad['registry_resources'][0]['columns'].append({'name':'extra','type':'int','ordinal_position':2})
    with pytest.raises(ValueError,match='collision'):build(bad)


def test_existing_numeric_interface_reconciliation_preserves_precision(tmp_path):
    from report_agent.connectors.routed_runtime import build_routed_runtime
    route,_=setup(tmp_path,physical='decimal',declared='decimal(10,0)')
    def build(p,s):
        resource={'database':'supplier','schema':'dbo','table':'items','source_sha256':'a'*64,'provenance':'old',
            'columns':[{'name':'id','type':'numeric','ordinal_position':1,'numeric_precision':p,'numeric_scale':s}]}
        return build_routed_runtime({'registry_resources':[resource]},native_capture_file=route['native_capture_file'],linked_capture_file=route['linked_capture_file'],server='datacenter',tables=['items'])
    assert build(10,0)['registry_resources'][0]['columns'][0]['type']=='numeric'
    for p,s in [(10,2),(12,0),(None,None)]:
        with pytest.raises(ValueError,match='collision'):build(p,s)
