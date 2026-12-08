import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import uuid
from backend_connection_api import API
from backend_http_bridge import BackendHTTP
from gateway import Actor

class FakeBackend:
    def __init__(self):self.calls=[]
    def health(self):return {'business_request_started':False}
    def call(self,operation,args,emit):
        self.calls.append((operation,args))
        sid=args.get('session_id') or str(uuid.uuid4());rid=str(uuid.uuid4())
        emit({'type':'answer','session_id':sid,'request_id':rid,'answer':'synthetic answer','diagnostic':'NEVER'})
        emit({'type':'private_debug','secret':'NEVER'})
        emit({'type':'table_export','session_id':sid,'request_id':rid,'table_id':'test','complete':True,'columns':['value'],'rows':[[0],[None]],'total_rows':2,'mock':True})
        return {'status':'success','answer':'synthetic answer','session_id':sid,'request_id':rid,'diagnostic':'NEVER'}

class APITest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.actor={'tenant':'synthetic-tenant','app':'synthetic-app','open_id':'synthetic-user'}
        principal={'tenant_id':self.actor['tenant'],'app_id':self.actor['app'],'user_id':self.actor['open_id']}
        self.directory={'people':[{**principal,'organization_id':'ORG','department_id':'DEPT'}],'companies':{'ORG':'DEMO01'},'departments':{'ORG':{'DEPT':'real-dept'}},'admins':[principal]}
        self.write('directory.json',self.directory)
        self.token='synth-token-'+'x'*40
        self.policy={'actor':self.actor,'token_sha256':hashlib.sha256(self.token.encode()).hexdigest(),'valid_until':'2099-01-01T00:00:00Z','directory':'directory.json','backend_root':'wenshu','database':'api.sqlite','backend_subject':'local-test:ADMIN','backend_department':'pilot'}
        self.write('policy.json',self.policy)
        self.backend=FakeBackend();self.api=API(self.root/'policy.json',self.backend)
    def tearDown(self):self.api.lock.close();self.temp.cleanup()
    def write(self,name,data):
        p=self.root/name;p.write_text(json.dumps(data));p.chmod(0o600)
    def payload(self,**kw):return dict(nonce=str(uuid.uuid4()),operation='ask',question='original question',**kw)
    def test_idempotency_stream_and_original_call(self):
        p=self.payload();job=self.api.submit(p);self.assertEqual(self.api.submit(p),job)
        self.api.work();self.assertFalse(self.api.work());result=self.api.get(job)
        self.assertEqual(result['state'],'done');self.assertEqual(len(self.backend.calls),1)
        args=self.backend.calls[0][1];self.assertEqual(args['question'],'original question')
        self.assertEqual(args['subject'],'local-test:ADMIN');self.assertFalse(args['diagnostic'])
        self.assertNotIn('NEVER',json.dumps(result));self.assertEqual(len(result['events']),2)
        self.assertEqual(result['events'][1]['event']['rows'],[[0],[None]])
        self.assertEqual(self.api.get(job,result['cursor'])['events'],[])
        p['question']='changed'
        with self.assertRaises(ValueError):self.api.submit(p)
    def test_unowned_session_and_client_role_rejected(self):
        with self.assertRaises(PermissionError):self.api.submit(self.payload(session_id=str(uuid.uuid4())))
        p=self.payload();p['role']='admin'
        with self.assertRaises(ValueError):self.api.submit(p)
    def test_token_and_revocation(self):
        with self.assertRaises(PermissionError):self.api.authorize('bad-token')
        job=self.api.submit(self.payload());self.directory['admins']=[];self.write('directory.json',self.directory)
        with self.assertRaises(PermissionError):self.api.get(job)
        self.api.work();self.assertEqual(self.backend.calls,[])
    def test_history_and_resume_must_belong_to_session(self):
        job=self.api.submit(self.payload());self.api.work();r=self.api.get(job)['result']
        good=dict(nonce=str(uuid.uuid4()),operation='resume',session_id=r['session_id'],request_id=r['request_id'])
        self.api.submit(good)
        good['nonce']=str(uuid.uuid4());good['request_id']=str(uuid.uuid4())
        with self.assertRaises(PermissionError):self.api.submit(good)
    def test_expiry_and_policy_change_fail_closed(self):
        self.policy['valid_until']='2000-01-01T00:00:00Z';self.write('policy.json',self.policy)
        with self.assertRaises(PermissionError):self.api.health()
    def test_changed_grant_blocks_queued_work_and_old_results(self):
        job=self.api.submit(self.payload())
        self.directory["departments"]["ORG"]["DEPT"]="changed-dept"
        self.write("directory.json",self.directory)
        self.api.work()
        self.assertEqual(self.backend.calls,[])
        with self.assertRaises(PermissionError):self.api.get(job)

    def test_gateway_wire_actor_and_complete_file_events(self):
        from gateway import Gateway
        from authorization import Directory
        self.write('client.json',{'url':'http://127.0.0.1:8769','token':self.token,'actor':self.actor})
        client=BackendHTTP(self.root/'client.json')
        def request(path,payload=None):
            if payload is not None:
                job=self.api.submit(payload);self.api.work();return {'job_id':job}
            job=path.split('/')[3].split('?')[0]
            return self.api.get(job,int(path.split('after=')[1]))
        client.request=request
        gateway=Gateway(self.root/'frontend.sqlite',Directory(self.root/'directory.json'))
        job=gateway.submit(Actor(**self.actor),'test-chat','test-event','test-message','original','original')
        self.assertTrue(gateway.work(client))
        with gateway.db() as db:
            row=db.execute('SELECT state,result FROM jobs WHERE id=?',(job,)).fetchone()
            self.assertEqual(row['state'],'done')
            self.assertEqual(json.loads(row['result'])['answer'],'synthetic answer')
            self.assertEqual(db.execute('SELECT count(*) FROM attachments').fetchone()[0],2)

    def test_single_admin_without_org_map_uses_backend_default_department(self):
        self.api.lock.close()
        self.policy.update(directory=None,backend_department=None,database='single.sqlite')
        self.write('policy.json',self.policy);self.api=API(self.root/'policy.json',self.backend)
        self.write('single-client.json',{'url':'http://127.0.0.1:8769','token':self.token,
                   'actor':self.actor,'single_admin_test':True,'valid_until':self.policy['valid_until']})
        from backend_http_bridge import SingleAdminDirectory
        directory=SingleAdminDirectory(self.root/'single-client.json')
        grant=directory.resolve(Actor(**self.actor))
        self.assertIsNone(grant['company']);self.assertIsNone(grant['department'])
        self.assertEqual(grant['role'],'admin')
        with self.assertRaises(PermissionError):directory.resolve(Actor('other','app','user'))
        client=BackendHTTP(self.root/'single-client.json');client.check_actor(grant,Actor(**self.actor))
        job=self.api.submit(self.payload());self.api.work()
        self.assertEqual(self.api.get(job)['state'],'done')
        self.assertIsNone(self.backend.calls[0][1]['department_id'])

    def test_prepare_single_admin_needs_no_company_or_department(self):
        import subprocess,sys
        self.write('actor.json',self.actor);target=self.root/'no-directory'
        result=subprocess.run([sys.executable,'-B',str(Path(__file__).with_name('prepare_backend_api.py')),
            '--actor',str(self.root/'actor.json'),'--out-dir',str(target),
            '--backend-root',str(self.root/'wenshu'),'--valid-until','2099-01-01T00:00:00Z'],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        policy=json.loads((target/'backend-api-policy.json').read_text())
        self.assertIsNone(policy['directory']);self.assertIsNone(policy['backend_department'])
        self.assertTrue(json.loads((target/'backend-api-client.json').read_text())['single_admin_test'])
        self.assertNotIn('FEISHU_DIRECTORY',json.loads((target/'service.backend-api.json').read_text()))

    def test_prepare_keeps_token_private_and_refuses_overwrite(self):
        import subprocess, sys
        self.write('actor.json',self.actor)
        target=self.root/'prepared'
        command=[sys.executable,'-B',str(Path(__file__).with_name('prepare_backend_api.py')),
                 '--actor',str(self.root/'actor.json'),'--directory',str(self.root/'directory.json'),
                 '--out-dir',str(target),'--backend-root',str(self.root/'wenshu'),
                 '--department','pilot','--valid-until','2099-01-01T00:00:00Z']
        result=subprocess.run(command,capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        client=json.loads((target/'backend-api-client.json').read_text())
        self.assertNotIn(client['token'],result.stdout+result.stderr)
        self.assertEqual((target/'backend-api-client.json').stat().st_mode & 0o777,0o600)
        result=subprocess.run(command,capture_output=True,text=True)
        self.assertNotEqual(result.returncode,0)

    def test_client_binding_and_no_redirect_remote_urls(self):
        config={'url':'http://127.0.0.1:8769','token':self.token,'actor':self.actor}
        self.write('client.json',config);client=BackendHTTP(self.root/'client.json')
        client.check_actor({'role':'admin'},Actor(**self.actor))
        with self.assertRaises(PermissionError):client.check_actor({'role':'employee'},Actor(**self.actor))
        with self.assertRaises(PermissionError):client.check_actor({'role':'admin'},Actor('t','a','other'))
        config['url']='http://example.com:8769';self.write('client.json',config)
        with self.assertRaises(ValueError):BackendHTTP(self.root/'client.json')

if __name__=='__main__':unittest.main()
