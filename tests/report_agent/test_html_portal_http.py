import json,threading
import http.client
from http.server import ThreadingHTTPServer
import pytest
from report_agent.portal.server import handler,password_record
from report_agent.portal.core import Portal
from tests.report_agent.test_html_portal import config,request

@pytest.fixture
def service(tmp_path):
 cfg=config(tmp_path);cfg['secure_cookies']=False;cfg['accounts']={r:{**password_record('synthetic-password'), 'role':r,'reviewer':'Synthetic '+r} for r in ('admin','finance','it')}
 portal=Portal(cfg);server=ThreadingHTTPServer(('127.0.0.1',0),handler(portal));server.daemon_threads=True
 t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
 yield portal,server.server_port
 server.shutdown();server.server_close();t.join()

def call(port,method,path,data=None,cookie='',csrf='',origin=None):
 c=http.client.HTTPConnection('127.0.0.1',port,timeout=10)
 headers={'Origin':origin or 'http://127.0.0.1:'+str(port),'Content-Type':'application/json','Cookie':cookie,'X-CSRF-Token':csrf}
 c.request(method,path,None if data is None else json.dumps(data).encode(),headers)
 r=c.getresponse();raw=r.read();out=(r.status,json.loads(raw),r.getheader('Set-Cookie'));c.close();return out

def login(port,name):
 code,data,cookie=call(port,'POST','/api/login',{'username':name,'password':'synthetic-password'});assert code==200
 cookie=cookie.split(';')[0];code,session,_=call(port,'GET','/api/session',cookie=cookie);return cookie,session['csrf']

def test_resolve_conflict_http_requires_authenticated_same_origin_and_csrf(service,monkeypatch):
 p,port=service
 p.config['workflow_mode']='excel_it'
 calls=[]
 def resolve(task_id,data,actor):
  calls.append((task_id,data,actor))
  return {'saved':True,'queued':True}
 monkeypatch.setattr(p,'resolve_report_conflict',resolve)
 path='/api/tasks/report-id/resolve-conflict'
 body={'option_id':'balance'}
 assert call(port,'POST',path,body)[0]==401
 cookie,csrf=login(port,'finance')
 assert call(port,'POST',path,body,cookie)[0]==403
 assert call(port,'POST',path,body,cookie,csrf,origin='https://another.invalid')[0]==403
 assert call(port,'POST',path,body,cookie,csrf)[:2]==(202,{'saved':True,'queued':True})
 assert calls==[('report-id',body,'finance')]

def test_json_auth_csrf_role_and_logout(service):
 p,port=service
 code,data,_=call(port,'GET','/api/tasks');assert code==401 and 'error' in data
 assert call(port,'GET','/api/notifications')[0]==401
 assert call(port,'POST','/api/login',{'username':'admin','password':'synthetic-password'},origin='https://evil.example')[0]==403
 cookie,csrf=login(port,'admin')
 assert call(port,'POST','/api/tasks',request(),cookie=cookie)[0]==403
 status,task,_=call(port,'POST','/api/tasks',request(),cookie=cookie,csrf=csrf);assert status==201
 code,events,_=call(port,'GET','/api/notifications',cookie=cookie);assert code==200 and events[0]['kind']=='created'
 f,token=login(port,'finance');assert call(port,'POST','/api/tasks',request(),cookie=f,csrf=token)[0]==403
 assert call(port,'GET','/report/'+task['id']+'/index.html')[0]==401
 assert call(port,'POST','/api/logout',{},cookie=cookie,csrf=csrf)[0]==200
 assert call(port,'GET','/api/tasks',cookie=cookie)[0]==401

def test_session_organization_and_notification_text_is_utf8(service):
 p,port=service
 p.config['accounts']['admin']['reviewer']='财务核对员'
 p.config['profiles']['sample']['label']='演示 · U9 自动检索'
 p.config['profiles']['sample']['organization']='DEMO02'
 cookie,csrf=login(port,'admin')
 title='委外订单报表（示例）'
 assert call(port,'POST','/api/tasks',{**request(),'title':title},cookie=cookie,csrf=csrf)[0]==201
 for path,expected in (
   ('/api/session', ['财务核对员']),
   ('/api/profiles', ['演示 · U9 自动检索','DEMO02']),
   ('/api/notifications', [title,'报表需求已保存']),
 ):
  conn=http.client.HTTPConnection('127.0.0.1',port,timeout=10)
  try:
   conn.request('GET',path,headers={'Cookie':cookie})
   reply=conn.getresponse()
   assert reply.status==200 and reply.getheader('Content-Type')=='application/json; charset=utf-8'
   text=reply.read().decode('utf-8',errors='strict')
   assert all(value in text for value in expected)
  finally:
   conn.close()


def test_bad_input_never_returns_html_or_starts_model(service):
 p,port=service;cookie,csrf=login(port,'admin')
 assert call(port,'POST','/api/tasks',{'sql':'DROP TABLE x'},cookie=cookie,csrf=csrf)[0] in {400,404}
 assert p.list_tasks()==[]

@pytest.mark.parametrize('role',['finance','it','admin'])
def test_excel_members_have_same_http_operations(service,monkeypatch,role):
 p,port=service;p.config['workflow_mode']='excel_it';cookie,csrf=login(port,role)
 monkeypatch.setattr(p,'create',lambda body,user:{'id':'shared-task','creator':user})
 monkeypatch.setattr(p,'enqueue',lambda tid,action,user:{'task_id':tid,'action':action,'creator':user})
 monkeypatch.setattr('report_agent.portal.excel_import.import_workbook',lambda body,root:{'imported':True})
 assert call(port,'POST','/api/import-excel',{},cookie=cookie,csrf=csrf)[0]==201
 assert call(port,'POST','/api/tasks',{'excel_import':{'sha256':'synthetic','field_ids':['f1']}},cookie=cookie,csrf=csrf)[0]==201
 for action in ('prepare','preview','generate'):
  code,data,_=call(port,'POST','/api/tasks/shared-task/'+action,{},cookie=cookie,csrf=csrf)
  assert code==202 and data['creator']==role
 assert call(port,'POST','/api/tasks/shared-task/generate',{})[0]==401
 assert call(port,'GET','/api/tasks/../../config',cookie=cookie)[0]==404


def test_clear_visible_notifications_keeps_tasks_and_allows_new_events(service):
 import time
 p,port=service;cookie,csrf=login(port,'admin')
 p.create(request(),'admin')
 assert call(port,'GET','/api/notifications',cookie=cookie)[1]
 p.config['notifications_since']=time.time()
 assert call(port,'GET','/api/notifications',cookie=cookie)[1]==[]
 p.create({**request(),'idempotency_key':'after-reset','title':'New task'},'admin')
 assert len(p.list_tasks())==2
 events=call(port,'GET','/api/notifications',cookie=cookie)[1]
 assert len(events)==1 and events[0]['title']=='New task'

def test_excel_http_rejects_stale_client_before_creating_task(service,monkeypatch):
 p,port=service;p.config['workflow_mode']='excel_it';cookie,csrf=login(port,'it');calls=[]
 monkeypatch.setattr(p,'create',lambda body,user:calls.append(body) or {'id':'new'})
 code,error,_=call(port,'POST','/api/tasks',{'excel_import':{'sha256':'old'}},cookie=cookie,csrf=csrf)
 assert code==400 and not calls
 assert '刷新' in error['error']
 code,_,_=call(port,'POST','/api/tasks',{'excel_import':{'field_ids':['f1']}},cookie=cookie,csrf=csrf)
 assert code==201 and len(calls)==1

def test_excel_create_queues_prepare_without_second_browser_request(service,monkeypatch):
 p,port=service;p.config['workflow_mode']='excel_it';cookie,csrf=login(port,'it');calls=[]
 monkeypatch.setattr(p,'create',lambda body,user:{'id':'uploaded','status':'draft'})
 monkeypatch.setattr(p,'enqueue',lambda tid,action,user:calls.append((tid,action)) or {'state':'queued','new_job':True})
 code,data,_=call(port,'POST','/api/tasks',{'excel_import':{'field_ids':['f1']}},cookie=cookie,csrf=csrf)
 assert code==201 and calls==[('uploaded','prepare')]
 assert data['preparation']['state']=='queued'
