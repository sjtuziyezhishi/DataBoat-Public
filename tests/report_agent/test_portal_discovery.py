from types import SimpleNamespace
from pathlib import Path
import json
import pytest
from report_agent.portal.discovery import select_tables
from report_agent.connectors.captured_linked import CapturedLinkedReadonlyTransport
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog
from report_agent.requirements.contracts import artifact_hash


@pytest.mark.parametrize('raw_only',[False,True])
def test_view_capture_uses_verified_route_endpoint_not_nonexistent_config_key(tmp_path,monkeypatch,raw_only):
 from report_agent.portal.discovery import capture_view_definitions
 base={'profiles_file':'private','profile_id':'readonly','database':'Gateway','expected_address':'gateway',
       'resources':[],'remote_resource_routes':[{'server':'DW','database':'Warehouse','schema':'dbo','table':'Orders','native_capture_file':'proof'}]}
 basefile=tmp_path/'base.json';basefile.write_text(json.dumps(base))
 (tmp_path/'inventory.json').write_text(json.dumps({'rows':[{'TABLE_TYPE':'VIEW','TABLE_NAME':'OrderView'}]}))
 runtime={'resources':[{'table':'OrderView'}],'captured_linked_route':{'server':'DW','database':'Warehouse','data_source':'warehouse'}}
 if raw_only:
  runtime['resources']=[{'table':'Orders'}]
  (tmp_path/'inventory.json').write_text(json.dumps({'rows':[{'TABLE_TYPE':'BASE TABLE','TABLE_NAME':'Orders'}]}))
 calls=[]
 class Transport:
  def __init__(self,*args,**kwargs):self.remote_routes=SimpleNamespace(endpoints={'DW':'warehouse'},verify_inventory=lambda _:None)
  def preflight(self):return {'connected':True}
  def fetch(self,*args):return [{'endpoint':'gateway'}]
  def _preview(self,sql,limit):
   calls.append(sql);assert limit==20 and 'sql_modules' in sql and 'EXEC' not in sql
   assert ',(0) DESC' not in sql  # SQL Server treats this as invalid ordinal0.
   return {'data':{'columns':[{'columnName':'object_name'},{'columnName':'definition'}],'rows':[['OrderView','CREATE VIEW dbo.OrderView AS SELECT ID FROM dbo.Orders']]}}
  def close(self):pass
 monkeypatch.setattr('report_agent.portal.discovery.RegisteredNativeReadonlyTransport',Transport)
 monkeypatch.setattr('report_agent.portal.discovery.probe_linked_server_inventory',lambda _: {'rows':[]})
 result=capture_view_definitions({'discovery_runtime':str(basefile)},runtime,tmp_path)
 assert result[0]['object_name']=='OrderView' and len(calls)==1
 assert capture_view_definitions({'discovery_runtime':str(basefile)},runtime,tmp_path)==result and len(calls)==1

def test_table_selection_uses_uploaded_context_not_fixed_signing_tables():
 class Client:
  def invoke(self,stage,instructions,payload,schema):
   assert stage=='requirements_catalogue'
   assert '委外' in str(payload)
   return SimpleNamespace(data={'tables':['demo_service_order_view'],'pending':['Check material amount']},usage={})
 inventory=[{'TABLE_SCHEMA':'dbo','TABLE_NAME':n} for n in ['demo_signing_records','demo_service_order_view']]
 result=select_tables({'title':'委外订单','fields':[{'label':'委外订单号'}]},inventory,Client())
 assert result['tables']==['demo_service_order_view']
 class Bad:
  def invoke(self,*args,**kwargs):return SimpleNamespace(data={'tables':['made_up_table'],'pending':[]},usage={})
 with pytest.raises(ValueError):select_tables({},inventory,Bad())


def test_explicit_existing_table_in_request_cannot_be_omitted_by_model():
 class Client:
  def invoke(self,*args,**kwargs):return SimpleNamespace(data={'tables':['Other'+str(i) for i in range(20)],'pending':[]},usage={})
 names=['RequiredView']+['Other'+str(i) for i in range(20)]
 inventory=[{'TABLE_SCHEMA':'dbo','TABLE_NAME':n} for n in names]
 r=select_tables({'unknowns':['来源 dbo.RequiredView，原始字段映射不变']},inventory,Client())
 assert r['tables'][0]=='RequiredView' and len(r['tables'])==20

def test_linked_capture_cannot_register_unmeasured_columns(tmp_path,monkeypatch):
 monkeypatch.setattr('report_agent.connectors.registered_native.load_profiles',lambda _:[])
 monkeypatch.setattr('report_agent.connectors.registered_native.resolve_profile',lambda *a:None)
 # Validate capture failures before touching the underlying native connection.
 capture={'server':'DW','database':'Warehouse','route':{'data_source':'approved-address'},'rows':[{'TABLE_NAME':'Orders','COLUMN_NAME':'Code','DATA_TYPE':'nvarchar'}]}
 file=tmp_path/'columns.json';file.write_text(json.dumps(capture))
 route={'server':'DW','database':'Warehouse','data_source':'approved-address','capture_file':str(file),'capture_sha256':'wrong'}
 from report_agent.connectors.registered_native import RegisteredNativeReadonlyTransport
 monkeypatch.setattr(RegisteredNativeReadonlyTransport,'__init__',lambda *a,**kw:None)
 resource={'database':'Warehouse','schema':'dbo','table':'Orders','source_sha256':'a'*64,'provenance':'captured','columns':[{'name':'Code','type':'nvarchar'}]}
 with pytest.raises(ValueError):CapturedLinkedReadonlyTransport({},catalog=RegisteredNamespaceCatalog([resource]),route=route)
 route['capture_sha256']=artifact_hash(capture)
 CapturedLinkedReadonlyTransport({},catalog=RegisteredNamespaceCatalog([resource]),route=route)
 resource['columns'][0]['name']='Unmeasured'
 with pytest.raises(ValueError):CapturedLinkedReadonlyTransport({},catalog=RegisteredNamespaceCatalog([resource]),route=route)

def test_new_excel_job_does_not_inherit_report_specific_fence(tmp_path):
 from tests.report_agent.test_html_portal import config,request
 from report_agent.portal.core import Portal,read
 cfg=config(tmp_path);cfg['profiles']['sample']['discovery_runtime']='/private/base.json'
 cfg['profiles']['sample']['readonly_preview_scope']={'table':'old-sign-only'}
 p=Portal(cfg);t=p.create(request(),'member');directory,_=p._paths(p.store.get(t['id']));job=read(directory/'job.json')
 assert job['discovery_runtime']=='/private/base.json' and 'readonly_preview_scope' not in job

def test_changed_discovery_configuration_can_retry_failed_prepare(tmp_path):
 from tests.report_agent.test_html_portal import config,request
 from report_agent.portal.core import Portal
 cfg=config(tmp_path);runtime=tmp_path/'discovery-base.json';runtime.write_text('{"route":"first"}')
 cfg['profiles']['sample']['discovery_runtime']=str(runtime)
 p=Portal(cfg);task=p.create(request(),'member');first=p.enqueue(task['id'],'prepare','member')
 claimed=p.store.claim();p.store.finish(claimed,'failed','configuration rejected')
 assert p.enqueue(task['id'],'prepare','member')['new_job'] is False
 runtime.write_text('{"route":"second"}')
 second=p.enqueue(task['id'],'prepare','member')
 assert second['new_job'] and second['job_id']!=first['job_id']
 assert len(p.store.jobs(task['id']))==2

def test_captured_linked_fetch_routes_only_registered_selects(tmp_path,monkeypatch):
 from report_agent.connectors.registered_native import RegisteredNativeReadonlyTransport
 from report_agent.execution.safety import UnsafeQueryError
 monkeypatch.setattr(RegisteredNativeReadonlyTransport,'__init__',lambda self,config,**kw:(setattr(self,'config',config),setattr(self,'catalog',kw['catalog'])) and None)
 capture={'server':'DW','database':'Warehouse','route':{'data_source':'approved-address'},'rows':[{'TABLE_NAME':'Orders','COLUMN_NAME':'Code','DATA_TYPE':'nvarchar'}]}
 file=tmp_path/'columns.json';file.write_text(json.dumps(capture))
 route={'server':'DW','database':'Warehouse','data_source':'approved-address','capture_file':str(file),'capture_sha256':artifact_hash(capture)}
 catalog=RegisteredNamespaceCatalog([{'database':'Warehouse','schema':'dbo','table':'Orders','source_sha256':'a'*64,'provenance':'captured','columns':[{'name':'Code','type':'nvarchar'}]}])
 t=CapturedLinkedReadonlyTransport({'database':'Gateway'},catalog=catalog,route=route)
 monkeypatch.setattr('report_agent.connectors.captured_linked.probe_linked_server_inventory',lambda _: {'rows':[{'name':'DW','server_id':1,'data_source':'approved-address'}]})
 calls=[]
 def preview(sql,limit):
  calls.append(sql);return {'data':{'columns':[{'columnName':'Code'}],'rows':[['sample']]}}
 t._preview=preview
 assert t.fetch('SELECT TOP(1) Code FROM Warehouse.dbo.Orders',1)==[{'Code':'sample'}]
 assert '[DW].[Warehouse].[dbo].[Orders]' in calls[0]
 calls.clear()
 assert t.fetch('SELECT TOP(1) Code,COUNT_BIG(*) AS n FROM Warehouse.dbo.Orders GROUP BY Code',1)==[{'Code':'sample'}]
 assert 'OPENQUERY([DW]' in calls[0] and 'GROUP BY' in calls[0]
 t.fetch("SELECT TOP(1) Code,COUNT_BIG(*) AS n FROM Warehouse.dbo.Orders WHERE Code=N'O''Reilly' GROUP BY Code",1)
 assert "N''O''''Reilly''" in calls[-1]
 calls[:]=calls[-1:]
 for sql in ['DELETE FROM Warehouse.dbo.Orders','SELECT TOP(1) Missing FROM Warehouse.dbo.Orders','SELECT TOP(1) Code FROM Other.dbo.Orders']:
  with pytest.raises((UnsafeQueryError,ValueError)):t.fetch(sql,1)
 assert len(calls)==1
 monkeypatch.setattr('report_agent.connectors.captured_linked.probe_linked_server_inventory',lambda _: {'rows':[{'name':'DW','server_id':1,'data_source':'changed'}]})
 with pytest.raises(ValueError,match='endpoint changed'):t.fetch('SELECT TOP(1) Code FROM Warehouse.dbo.Orders',1)
 assert len(calls)==1
