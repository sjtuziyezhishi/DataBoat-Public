"""Frontend bridge to the additive loopback backend API; never submits arbitrary identity."""
import json
from pathlib import Path
import time
import uuid
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler
from backend_connection_api import private_json, single_admin_grant

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

class BackendHTTP:
    def __init__(self,path):
        self.path=Path(path)
        self.config=private_json(self.path)
        if set(self.config) not in ({'url','token','actor'}, {'url','token','actor','single_admin_test','valid_until'}):raise ValueError('API客户端配置字段无效')
        u=urlsplit(self.config['url'])
        if u.scheme!='http' or u.hostname!='127.0.0.1' or not u.port or u.path not in ('','/') or u.query or u.fragment or u.username:
            raise ValueError('首版只允许本机127.0.0.1 API')
        if not isinstance(self.config['token'],str) or len(self.config['token'])<32:raise ValueError('API token过短')
        self.base=self.config['url'].rstrip('/')
        self.http=build_opener(ProxyHandler({}),NoRedirect())

    def bound_grant(self,actor):
        from dataclasses import asdict
        identity=json.loads(actor) if isinstance(actor,str) else asdict(actor)
        if self.config.get('single_admin_test') is not True or identity!=self.config['actor'] or private_json(self.path)!=self.config:
            raise PermissionError('仅允许私有配置明确绑定的管理员测试账号')
        return single_admin_grant(identity,self.config['valid_until'])

    def request(self,path,payload=None):
        request=Request(self.base+path,data=None if payload is None else json.dumps(payload,ensure_ascii=False).encode(),
                        headers={'Authorization':'Bearer '+self.config['token'],'Content-Type':'application/json'})
        try:
            with self.http.open(request,timeout=20) as response:return json.load(response)
        except HTTPError as error:
            if error.code==403:raise PermissionError('后端API未授权或归属校验失败') from None
            raise RuntimeError('backend_api_http_error') from None

    def check_actor(self,grant,actor):
        from dataclasses import asdict
        identity = json.loads(actor) if isinstance(actor, str) else asdict(actor)
        if identity!=self.config['actor'] or grant['role']!='admin':raise PermissionError('仅允许指定的管理员测试账号')
        if self.config.get('single_admin_test') is True and grant!=self.bound_grant(actor):raise PermissionError('测试授权不匹配')

    def call(self,operation,grant,actor,session,emit=lambda event:None,**kwargs):
        self.check_actor(grant,actor)
        payload=dict(nonce=str(uuid.uuid4()),operation=operation,session_id=session,**kwargs)
        # POST occurs exactly once. A timeout never automatically submits another ask.
        job=self.request('/v1/jobs',payload)['job_id'];cursor=0
        while True:
            result=self.request('/v1/jobs/'+job+'?after='+str(cursor))
            for item in result['events']:
                emit(item['event']);cursor=item['cursor']
            if result['state'] in ('done','interrupted') and len(result['events'])<100:
                if result['state']=='interrupted':
                    from result_status import BackendCallError
                    raise BackendCallError(result.get('error') or 'backend_error')
                return result['result']
            time.sleep(.2)

    def ask(self,question,grant,actor,session,progress,emit):
        return self.call('ask',grant,actor,session,emit,question=question,progress=progress)

    def history(self,grant,session):
        if not session:return []
        from gateway import Actor
        return self.call('history',grant,Actor(**self.config['actor']),session)

    def pending(self,grant,session):
        if not session:return {'skills':[],'semantics':[]}
        from gateway import Actor
        return self.call('pending',grant,Actor(**self.config['actor']),session)

    def resume(self,request_id,grant,actor,session,progress,emit):
        return self.call('resume',grant,actor,session,emit,request_id=request_id,progress=progress)


class SingleAdminDirectory:
    def __init__(self,client_path):self.path=client_path
    def resolve(self,actor):return BackendHTTP(self.path).bound_grant(actor)
