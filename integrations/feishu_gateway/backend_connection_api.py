"""Additive backend-side HTTP facade. Only one explicitly bound admin pilot; no core edits."""
import argparse
from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
import uuid

from authorization import Directory, instant
from bridge import Pilot
from gateway import Actor
from process_lock import acquire


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def private_json(path):
    path = Path(path)
    if path.is_symlink() or path.stat().st_mode & 0o077 or path.stat().st_uid != os.getuid():
        raise PermissionError('配置须为本账号所有且权限0600')
    return json.loads(path.read_text())


def single_admin_grant(actor, valid_until):
    expires = instant(valid_until)
    if time.time() >= expires:raise PermissionError('管理员测试绑定已到期')
    return {'subject':'feishu:'+hashlib.sha256(canonical(actor).encode()).hexdigest(),
            'company':None,'department':None,'pilot_department':None,'role':'admin',
            'identity_source':'explicit_single_admin_test','expires_at':expires,
            'read_only':True,'data_scope':'all_configured_companies'}


class API:
    def __init__(self, policy_path, backend=None):
        self.policy_path = Path(policy_path).resolve()
        self.policy = private_json(self.policy_path)
        p = self.policy
        if set(p) != {'actor', 'token_sha256', 'valid_until', 'directory', 'backend_root', 'database', 'backend_subject', 'backend_department'}:
            raise ValueError('配置字段不完整或包含未知字段')
        if set(p['actor']) != {'tenant', 'app', 'open_id'} or not all(isinstance(v, str) and v.strip() for v in p['actor'].values()):
            raise ValueError('需要明确的唯一飞书账号')
        if p['backend_subject'] != 'local-test:ADMIN' or p['backend_department'] not in (None, 'pilot', 'comparison'):
            raise ValueError('仅支持负责人确认的单管理员本地试点')
        if not isinstance(p['token_sha256'], str) or len(p['token_sha256']) != 64 or any(c not in '0123456789abcdef' for c in p['token_sha256']):
            raise ValueError('需要有效token_sha256')
        self.actor = Actor(**p['actor'])
        self.directory = Directory(self.policy_path.parent / p['directory']) if p['directory'] is not None else None
        self.authorize()
        self.backend = backend if backend is not None else Pilot(self.policy_path.parent / p['backend_root'])
        self.path = (self.policy_path.parent / p['database']).resolve()
        if self.path.is_symlink() or self.path.suffix != '.sqlite':
            raise ValueError('任务库须为独立.sqlite文件')
        root = (self.policy_path.parent / p['backend_root']).resolve()
        if self.path == root or root in self.path.parents or 'migration' in self.path.parts:
            raise ValueError('任务库不能写入后端或migration')
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = acquire(self.path)
        with self.db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS binding(value TEXT);
                CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,nonce TEXT UNIQUE,payload TEXT,state TEXT,result TEXT,error TEXT,grant_json TEXT);
                CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,job TEXT,payload TEXT);
                CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY,session TEXT);''')
            binding = canonical({k:p[k] for k in ('actor','backend_root','backend_subject','backend_department')})
            old = db.execute('SELECT value FROM binding').fetchone()
            if old and old[0] != binding:
                raise PermissionError('任务库已绑定其他身份；禁止改绑旧历史')
            if not old: db.execute('INSERT INTO binding VALUES(?)',(binding,))
            db.execute("UPDATE jobs SET state='interrupted',error='service_restarted' WHERE state='running'")
        self.path.chmod(0o600)

    @contextmanager
    def db(self):
        with sqlite3.connect(self.path, timeout=30) as db:
            db.row_factory = sqlite3.Row
            yield db

    def authorize(self, token=None):
        # Policy changes require a controlled restart; never silently rebind history.
        if private_json(self.policy_path) != self.policy or time.time() >= instant(self.policy['valid_until']):
            raise PermissionError('试点策略变更或到期')
        if token is not None and not hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), self.policy['token_sha256']):
            raise PermissionError('unauthorized')
        grant = (self.directory.resolve(self.actor) if self.directory is not None
                 else single_admin_grant(self.policy['actor'],self.policy['valid_until']))
        if grant['role'] != 'admin': raise PermissionError('管理员名单未授权')
        return grant

    def health(self):
        self.authorize()
        return {'mode':'single_admin_pilot','business_request_started':False,'backend':self.backend.health()}

    def submit(self, payload):
        grant = self.authorize()
        allowed = {'nonce','operation','question','session_id','request_id','progress'}
        if not isinstance(payload,dict) or set(payload)-allowed or not {'nonce','operation'} <= set(payload):
            raise ValueError('不允许客户端提供身份、角色、路径或未知字段')
        uuid.UUID(payload['nonce'])
        op = payload['operation']
        if op not in ('ask','history','pending','resume'): raise ValueError('operation')
        if 'progress' in payload and type(payload['progress']) is not bool: raise ValueError('progress')
        if op=='ask' and (not isinstance(payload.get('question'),str) or not payload['question'].strip()): raise ValueError('question')
        for k in ('session_id','request_id'):
            if payload.get(k) is not None: uuid.UUID(payload[k])
        if op!='ask' and not payload.get('session_id'): raise ValueError('需要本接口已有会话')
        if op=='resume' and not payload.get('request_id'): raise ValueError('需要原请求编号')
        encoded=canonical(payload)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute('SELECT * FROM jobs WHERE nonce=?',(payload['nonce'],)).fetchone()
            if old:
                if old['grant_json']!=canonical(grant): raise PermissionError('授权已变化')
                if old['payload']!=encoded: raise ValueError('幂等键冲突')
                return old['id']
            if payload.get('session_id') and not db.execute('SELECT 1 FROM sessions WHERE id=?',(payload['session_id'],)).fetchone():
                raise PermissionError('不是本接口拥有的会话')
            if op=='resume' and not db.execute('SELECT 1 FROM requests WHERE id=? AND session=?',(payload['request_id'],payload['session_id'])).fetchone():
                raise PermissionError('不是本会话拥有的请求')
            identity=uuid.uuid4().hex
            db.execute('INSERT INTO jobs VALUES(?,?,?,\'queued\',NULL,NULL,?)',(identity,payload['nonce'],encoded,canonical(grant)))
            return identity

    def get(self, job, after=0):
        grant = self.authorize()
        if type(after) is not int or after<0: raise ValueError('cursor')
        with self.db() as db:
            row=db.execute('SELECT * FROM jobs WHERE id=?',(job,)).fetchone()
            if not row or row['grant_json']!=canonical(grant): raise PermissionError('job不可访问或授权已变化')
            events=db.execute('SELECT * FROM events WHERE job=? AND id>? ORDER BY id LIMIT 100',(job,after)).fetchall()
            return {'job_id':job,'state':row['state'],'result':json.loads(row['result']) if row['result'] else None,
                    'error':row['error'],'events':[{'cursor':e['id'],'event':json.loads(e['payload'])} for e in events],
                    'cursor':events[-1]['id'] if events else after}

    def work(self):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY rowid LIMIT 1").fetchone()
            if not row:return False
            db.execute("UPDATE jobs SET state='running' WHERE id=?",(row['id'],))
        def event(data):
            # Never return diagnostics, SQL or arbitrary internal event fields.
            fields={'progress':('message',),'answer':('answer',),'restored_answer':('answer','origin_request_id'),
                    'analysis_step':('number','max_steps'),'notice':('message',),
                    'skill_suggestion':('proposal','message'),'semantic_suggestion':('items','message'),
                    'semantic_updates':('items',),'table_export':('table_id','query_id','complete','columns','rows','total_rows','mock')}
            if data.get('type') not in fields:return
            safe={k:data[k] for k in ('type','request_id','session_id',*fields[data['type']]) if k in data}
            if canonical(self.authorize())!=row['grant_json']:raise PermissionError('授权已变化')
            with self.db() as db:
                db.execute('INSERT INTO events(job,payload) VALUES(?,?)',(row['id'],canonical(safe)))
                sid=data.get('session_id');rid=data.get('request_id')
                if sid:db.execute('INSERT OR IGNORE INTO sessions VALUES(?)',(sid,))
                if sid and rid:db.execute('INSERT OR IGNORE INTO requests VALUES(?,?)',(rid,sid))
        try:
            if canonical(self.authorize())!=row['grant_json']:raise PermissionError('授权已变化')
            p=json.loads(row['payload'])
            args={'subject':self.policy['backend_subject'],'department_id':self.policy['backend_department'],'session_id':p.get('session_id')}
            op=p['operation']
            if op=='ask':args.update(question=p['question'],execute=True,diagnostic=False,progress=p.get('progress',False),background_followup=False)
            if op=='resume':args.update(request_id=p['request_id'],progress=p.get('progress',False))
            result=self.backend.call(op,args,event)
            if canonical(self.authorize())!=row['grant_json']:raise PermissionError('授权已变化')
            if op in ('ask','resume'):
                keep=('request_id','session_id','status','answer','answer_completion','review_pending','executed','memory_updated','result_released','pending_skill_proposals','pending_semantic_proposals','skill_proposal','skill_confirmation','semantic_confirmation','semantic_updates','new_business_queries','already_completed')
                original=result
                result={k:v for k,v in original.items() if k in keep}
                for key in ('skill_followup_error','semantic_followup_error'):
                    if original.get(key):result[key]=True
                if result.get('session_id'):
                    with self.db() as db:
                        db.execute('INSERT OR IGNORE INTO sessions VALUES(?)',(result['session_id'],))
                        if result.get('request_id'):db.execute('INSERT OR IGNORE INTO requests VALUES(?,?)',(result['request_id'],result['session_id']))
            with self.db() as db:db.execute("UPDATE jobs SET state='done',result=? WHERE id=?",(canonical(result),row['id']))
        except Exception as error:
            from result_status import safe_error_code
            with self.db() as db:db.execute("UPDATE jobs SET state='interrupted',error=? WHERE id=?",(safe_error_code(error),row['id']))
        return True


def handler(api):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def handle_request(self):
            try:
                auth=self.headers.get('Authorization','')
                if not auth.startswith('Bearer ') or len(auth)<40:raise PermissionError()
                api.authorize(auth[7:])
                from urllib.parse import urlsplit,parse_qs
                url=urlsplit(self.path)
                if self.command=='GET' and url.path=='/v1/health':result=api.health();code=200
                elif self.command=='POST' and url.path=='/v1/jobs':
                    size=int(self.headers.get('Content-Length','0'))
                    if not 0<size<=65536 or self.headers.get('Transfer-Encoding'):raise ValueError()
                    result={'job_id':api.submit(json.loads(self.rfile.read(size)))};code=202
                elif self.command=='GET' and url.path.startswith('/v1/jobs/'):
                    result=api.get(url.path.rsplit('/',1)[-1],int(parse_qs(url.query).get('after',['0'])[0]));code=200
                else:result={'error':'not_found'};code=404
            except PermissionError:result={'error':'unauthorized_or_not_owned'};code=403
            except (ValueError,TypeError,KeyError):result={'error':'invalid_request'};code=400
            except Exception:result={'error':'service_unavailable'};code=503
            raw=canonical(result).encode();self.send_response(code)
            self.send_header('Content-Type','application/json; charset=utf-8');self.send_header('Content-Length',str(len(raw)))
            self.end_headers();self.wfile.write(raw)
        do_GET=handle_request
        do_POST=handle_request
    return Handler


def main():
    p=argparse.ArgumentParser();p.add_argument('--policy',required=True);p.add_argument('--port',type=int,default=8769);p.add_argument('--check',action='store_true');args=p.parse_args()
    os.umask(0o077)
    api=API(args.policy)
    if args.check:print(canonical(api.health()));return
    stop=threading.Event()
    def loop():
        while not stop.is_set():
            if not api.work():stop.wait(.2)
    worker=threading.Thread(target=loop)
    server=ThreadingHTTPServer(('127.0.0.1',args.port),handler(api))
    worker.start()
    print(canonical({'listening':'127.0.0.1','port':args.port,'mode':'single_admin_pilot'}),flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:
        server.server_close();stop.set();worker.join();api.lock.close()

if __name__=='__main__':main()
