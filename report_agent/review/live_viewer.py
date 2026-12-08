"""Authenticated, narrowly scoped native FineReport viewer gateway."""
import json
from pathlib import Path
import http.client
import logging
from urllib.parse import urlsplit, parse_qs, unquote

LIVE_TEMPLATE = 'demo/orders.cpt'
MAX_NATIVE_RESPONSE_BYTES = 96 * 1024 * 1024
_VIEW_TEMPLATES = {LIVE_TEMPLATE}
_VIEW_ENDPOINTS = {
 'GET': {'/webroot/decision/view/report','/webroot/decision/resources','/webroot/decision/detect/enable','/webroot/decision/esd/last/updated','/webroot/decision/v10/cloud/file'},
 'POST': {'/webroot/decision/view/report','/webroot/decision/preview/info/collect','/webroot/decision/report/check/frontEndException'},
}

def allowed_viewer_request(method, path, *, allowed_templates=None):
 u=urlsplit(path)
 if u.path not in _VIEW_ENDPOINTS.get(method,set()):return False
 templates=parse_qs(u.query).get('viewlet',[])
 allowed = _VIEW_TEMPLATES if allowed_templates is None else allowed_templates
 return not templates or (len(templates)==1 and unquote(templates[0]).lstrip('/') in allowed)

def upstream_headers(headers):
 blocked={'connection','content-length','transfer-encoding','keep-alive','te','trailer','upgrade','proxy-authorization','proxy-authenticate','accept-encoding'}
 result={k:v for k,v in headers.items() if k.lower() not in blocked}
 result['Accept-Encoding']='identity'
 return result

def downstream_headers(headers):
 blocked={'connection','content-length','content-type','content-encoding','transfer-encoding','keep-alive','te','trailer','upgrade','server','date','cache-control'}
 return {k:(v.replace('http://127.0.0.1:18091','') if k.lower()=='location' else v) for k,v in headers if k.lower() not in blocked}

def with_live_viewer(base_handler, credentials_path, *, template=LIVE_TEMPLATE, companion_templates=None, initial_parameters=None):
 if initial_parameters is not None and (not isinstance(initial_parameters,dict) or set(initial_parameters)&{'viewlet','op'}):
  raise ValueError('Initial parameters cannot override the approved viewer template')
 templates = {template, *(_VIEW_TEMPLATES - {LIVE_TEMPLATE} if companion_templates is None else companion_templates)}
 for name in templates:
  if not isinstance(name,str) or not name.endswith('.cpt') or name.startswith('/') or '\\' in name or '..' in name.split('/') or any(c in name for c in ('?', '#', ':', '\r', '\n')):
   raise ValueError('Viewer templates must be relative CPT paths')
 class LiveHandler(base_handler):
  def live_request(self):
   path=urlsplit(self.path).path
   if path!='/live-report' and not path.startswith('/webroot/'):return False
   if not self.session():
    self.reply(303,'',headers={'Location':'/login'});return True
   if path=='/live-report':
    if self.command!='GET':self.reply(405,'Method not allowed');return True
    try:
     credentials=json.loads(Path(credentials_path).read_text(encoding='utf8'))
     conn=http.client.HTTPConnection('127.0.0.1',18091,timeout=20)
     payload=json.dumps({**credentials,'encrypted':False,'validity':-1})
     conn.request('POST','/webroot/decision/login',body=payload,headers={'Content-Type':'application/json'})
     response=conn.getresponse();data=json.loads(response.read());conn.close();token=data['data']['accessToken']
     if not isinstance(token,str) or '\r' in token or '\n' in token:raise ValueError('Invalid token')
     from urllib.parse import urlencode
     parameters = {'viewlet': template, 'op': 'view'}
     parameters.update(initial_parameters or {})
     self.reply(303,'',headers={'Location':'/webroot/decision/view/report?'+urlencode(parameters),'Set-Cookie':'fine_auth_token='+token+'; Path=/webroot; SameSite=Lax'})
    except Exception:self.reply(503,'<meta charset="utf-8">实时报表暂未就绪，请稍后重试。<a href="/balance-proposal/index.html">返回审核页</a>')
    return True
   if not allowed_viewer_request(self.command,self.path,allowed_templates=templates):self.reply(404,'Not found');return True
   try:
    # FineReport control requests may legitimately POST an empty body.
    # Keep the review-answer reader's nonempty requirement unchanged.
    body=(b'' if int(self.headers.get('Content-Length','0'))==0 else self.body()) if self.command=='POST' else None
    if body:
     values=parse_qs(body.decode(errors='replace'));requested_templates=values.get('viewlet',[])
     if requested_templates and (len(requested_templates)!=1 or unquote(requested_templates[0]).lstrip('/') not in self.allowed_templates):self.reply(403,'Template not allowed');return True
    headers=upstream_headers(self.headers)
    conn=http.client.HTTPConnection('127.0.0.1',18091,timeout=90);conn.request(self.command,self.path,body=body,headers=headers);response=conn.getresponse();content=response.read(MAX_NATIVE_RESPONSE_BYTES+1)
    if len(content)>MAX_NATIVE_RESPONSE_BYTES:
     logging.getLogger(__name__).warning('Native response exceeds budget bytes_read=%s budget=%s',len(content),MAX_NATIVE_RESPONSE_BYTES)
     raise ValueError('Response too large')
    encoding=response.getheader('Content-Encoding','').lower()
    if encoding=='gzip':
     import gzip
     content=gzip.decompress(content)
    elif encoding=='deflate':
     import zlib
     content=zlib.decompress(content)
    forwarded=downstream_headers(response.getheaders())
    self.reply(response.status,content,response.getheader('Content-Type','application/octet-stream'),headers=forwarded);conn.close()
   except Exception as error:
    logging.getLogger(__name__).warning('Native viewer forwarding failed method=%s path=%s error_type=%s',self.command,path,type(error).__name__)
    self.reply(502,'实时报表请求失败，请重试。')
   return True
  def do_GET(self):
   if not self.live_request():super().do_GET()
  def do_POST(self):
   if not self.live_request():super().do_POST()
 LiveHandler.allowed_templates = templates
 return LiveHandler
