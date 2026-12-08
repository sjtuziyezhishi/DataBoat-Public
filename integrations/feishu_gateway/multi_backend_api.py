"""Authenticated multi-principal loopback facade, with backend-owned identities."""
import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import hmac
import json
import os
from pathlib import Path
import sqlite3
import threading
import uuid

from authorization import canonical
from backend_connection_api import private_json
from gateway import Actor
from multi_backend import IndependentBackend
from multi_identity import MultiDirectory
from process_lock import acquire
from result_status import safe_error_code
from multi_diagnostics import describe

EVENT_FIELDS = {
    'progress': ('message',), 'answer': ('answer',),
    'restored_answer': ('answer', 'origin_request_id'), 'analysis_step': ('number', 'max_steps'),
    'notice': ('message',), 'skill_suggestion': ('proposal', 'message'),
    'semantic_suggestion': ('items', 'message'), 'semantic_updates': ('items',),
    'table_export': ('table_id', 'query_id', 'complete', 'columns', 'rows', 'total_rows', 'mock')}
RESULT_FIELDS = {'request_id', 'session_id', 'status', 'answer', 'answer_completion', 'review_pending',
                 'executed', 'memory_updated', 'result_released', 'pending_skill_proposals',
                 'pending_semantic_proposals', 'skill_proposal', 'skill_confirmation',
                 'semantic_confirmation', 'semantic_updates', 'new_business_queries', 'already_completed'}


class MultiAPI:
    def __init__(self, policy, backend=None):
        self.policy_path = Path(policy).absolute()
        self.policy = p = private_json(self.policy_path)
        if set(p) != {'schema_version', 'directory', 'backend_root', 'database', 'tokens'} or p['schema_version'] != 2:
            raise ValueError('invalid_multi_policy')
        seen, hashes = set(), set()
        for token in p['tokens']:
            if set(token) != {'actor', 'sha256'}:
                raise ValueError('invalid_token_entry')
            actor = Actor(**token['actor'])
            if not all(isinstance(v, str) and v for v in vars(actor).values()):
                raise ValueError('invalid_actor')
            key, digest = canonical(vars(actor)), token['sha256']
            if key in seen or digest in hashes or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
                raise ValueError('duplicate_or_invalid_token')
            seen.add(key); hashes.add(digest)
        base = self.policy_path.parent
        root = (base / p['backend_root']).resolve()
        self.directory = MultiDirectory(base / p['directory'])
        self.directory.entries()
        self.backend = backend if backend is not None else IndependentBackend(root)
        self.path = (base / p['database']).absolute()
        if self.path.is_symlink() or self.path.suffix != '.sqlite' or root in self.path.resolve().parents or 'migration' in self.path.parts:
            raise ValueError('invalid_private_database')
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = acquire(self.path)
        with self.db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS binding(value TEXT);
                CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,owner TEXT,nonce TEXT,payload TEXT,
                    state TEXT,result TEXT,error TEXT,grant_json TEXT, UNIQUE(owner,nonce));
                CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,job TEXT,payload TEXT);
                CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY,owner TEXT);
                CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY,session TEXT,owner TEXT);''')
            columns = {r['name'] for r in db.execute('PRAGMA table_info(jobs)')}
            for name in ('error_type', 'error_stage'):
                if name not in columns:
                    db.execute('ALTER TABLE jobs ADD COLUMN ' + name + ' TEXT')
            binding = canonical({'schema': 2, 'backend_root': str(root), 'directory': str(self.directory.path)})
            prior = db.execute('SELECT value FROM binding').fetchone()
            if prior and prior[0] != binding:
                raise PermissionError('database_binding_mismatch')
            if not prior:
                db.execute('INSERT INTO binding VALUES(?)', (binding,))
            db.execute("UPDATE jobs SET state='interrupted',error='service_restarted' WHERE state='running'")
        self.path.chmod(0o600)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def resolve(self, actor):
        if private_json(self.policy_path) != self.policy:
            raise PermissionError('policy_changed_restart_required')
        if not any(t['actor'] == vars(actor) for t in self.policy['tokens']):
            raise PermissionError('actor_not_bound')
        return self.directory.resolve(actor)

    def authenticate(self, token):
        digest = hashlib.sha256(token.encode()).hexdigest()
        matches = [t for t in self.policy['tokens'] if hmac.compare_digest(t['sha256'], digest)]
        if len(matches) != 1:
            raise PermissionError('unauthorized')
        actor = Actor(**matches[0]['actor'])
        self.resolve(actor)
        return actor

    def health(self, actor):
        grant = self.resolve(actor)
        self.backend.authorize(grant)
        return {'mode': 'multi_principal', 'independent_identity': True,
                'business_request_started': False, 'backend': self.backend.health()}

    def submit(self, actor, payload):
        grant = self.resolve(actor)
        allowed = {'nonce', 'operation', 'question', 'session_id', 'request_id', 'progress'}
        if not isinstance(payload, dict) or set(payload) - allowed or not {'nonce', 'operation'} <= set(payload):
            raise ValueError('identity_or_unknown_client_fields')
        uuid.UUID(payload['nonce'])
        op = payload['operation']
        if op not in ('ask', 'history', 'pending', 'resume'):
            raise ValueError('invalid_operation')
        if 'progress' in payload and type(payload['progress']) is not bool:
            raise ValueError('invalid_progress')
        if op == 'ask' and (not isinstance(payload.get('question'), str) or not payload['question'].strip()):
            raise ValueError('invalid_question')
        for key in ('session_id', 'request_id'):
            if payload.get(key) is not None:
                uuid.UUID(payload[key])
        if op != 'ask' and not payload.get('session_id'):
            raise ValueError('session_required')
        if op == 'resume' and not payload.get('request_id'):
            raise ValueError('request_required')
        owner = canonical(vars(actor))
        self.backend.authorize(grant)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if self.resolve(actor) != grant:
                raise PermissionError('authorization_changed')
            prior = db.execute('SELECT * FROM jobs WHERE owner=? AND nonce=?', (owner, payload['nonce'])).fetchone()
            if prior:
                if prior['grant_json'] != canonical(grant):
                    raise PermissionError('authorization_changed')
                if prior['payload'] != canonical(payload):
                    raise ValueError('nonce_conflict')
                return prior['id']
            sid = payload.get('session_id')
            if sid and not db.execute('SELECT 1 FROM sessions WHERE id=? AND owner=?', (sid, owner)).fetchone():
                raise PermissionError('session_not_owned')
            if op == 'resume' and not db.execute('SELECT 1 FROM requests WHERE id=? AND session=? AND owner=?',
                                                (payload['request_id'], sid, owner)).fetchone():
                raise PermissionError('request_not_owned')
            job = uuid.uuid4().hex
            db.execute("INSERT INTO jobs(id,owner,nonce,payload,state,result,error,grant_json) VALUES(?,?,?,?,'queued',NULL,NULL,?)",
                       (job, owner, payload['nonce'], canonical(payload), canonical(grant)))
            return job

    def get(self, actor, job, after=0):
        grant = self.resolve(actor)
        if type(after) is not int or after < 0:
            raise ValueError('invalid_cursor')
        with self.db() as db:
            row = db.execute('SELECT * FROM jobs WHERE id=?', (job,)).fetchone()
            if not row or row['owner'] != canonical(vars(actor)) or row['grant_json'] != canonical(grant):
                raise PermissionError('job_not_owned_or_authorization_changed')
            self.backend.authorize(grant)
            if self.resolve(actor) != grant:
                raise PermissionError('authorization_changed')
            events = db.execute('SELECT * FROM events WHERE job=? AND id>? ORDER BY id LIMIT 100', (job, after)).fetchall()
            return {'job_id': job, 'state': row['state'], 'result': json.loads(row['result']) if row['result'] else None,
                    'error': row['error'], 'error_type': row['error_type'], 'error_stage': row['error_stage'],
                    'events': [{'cursor': e['id'], 'event': json.loads(e['payload'])} for e in events],
                    'cursor': events[-1]['id'] if events else after}

    def remember(self, db, sid, rid, owner, requested_session):
        if rid:
            uuid.UUID(rid)
        if not sid:
            if rid:
                # The original backend emits progress before Memory.create().
                # Bind the request to its actor now; only the backend can supply
                # the real session later. A NULL-session request is not resumable.
                old = db.execute('SELECT session,owner FROM requests WHERE id=?', (rid,)).fetchone()
                if old and (old['owner'] != owner or (requested_session and old['session'] not in (None, requested_session))):
                    raise PermissionError('backend_request_collision')
                db.execute('INSERT OR IGNORE INTO requests VALUES(?,?,?)', (rid, None, owner))
            return
        uuid.UUID(sid)
        if requested_session and requested_session != sid:
            raise PermissionError('backend_changed_session')
        existing = db.execute('SELECT owner FROM sessions WHERE id=?', (sid,)).fetchone()
        if existing and existing['owner'] != owner:
            raise PermissionError('backend_session_collision')
        db.execute('INSERT OR IGNORE INTO sessions VALUES(?,?)', (sid, owner))
        if rid:
            old = db.execute('SELECT session,owner FROM requests WHERE id=?', (rid,)).fetchone()
            if old and (old['session'] not in (None, sid) or old['owner'] != owner):
                raise PermissionError('backend_request_collision')
            db.execute('INSERT OR IGNORE INTO requests VALUES(?,?,?)', (rid, sid, owner))
            db.execute('UPDATE requests SET session=? WHERE id=? AND owner=? AND session IS NULL', (sid, rid, owner))

    def work(self):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY rowid LIMIT 1").fetchone()
            if row is None:
                return False
            db.execute("UPDATE jobs SET state='running' WHERE id=?", (row['id'],))
        actor = Actor(**json.loads(row['owner']))
        payload = json.loads(row['payload'])
        phase = ['api_authorize']

        def current():
            grant = self.resolve(actor)
            if canonical(grant) != row['grant_json']:
                raise PermissionError('authorization_changed')
            return grant

        def event(data):
            phase[0] = 'api_event_store'
            kind = data.get('type')
            if kind not in EVENT_FIELDS:
                return
            current()
            safe = {k: data[k] for k in ('type', 'request_id', 'session_id', *EVENT_FIELDS[kind]) if k in data}
            with self.db() as db:
                self.remember(db, data.get('session_id'), data.get('request_id'), row['owner'], payload.get('session_id'))
                db.execute('INSERT INTO events(job,payload) VALUES(?,?)', (row['id'], canonical(safe)))
            phase[0] = 'api_dispatch'

        try:
            grant = current()
            self.backend.authorize(grant)
            args = {'subject': grant['subject'], 'department_id': grant['department'], 'session_id': payload.get('session_id')}
            op = payload['operation']
            if op == 'ask':
                args.update(question=payload['question'], execute=True, diagnostic=False,
                            background_followup=False, progress=payload.get('progress', False))
            if op == 'resume':
                args.update(request_id=payload['request_id'], progress=payload.get('progress', False))
            phase[0] = 'api_dispatch'
            result = self.backend.call(op, args, grant, event)
            phase[0] = 'api_result_store'
            current(); self.backend.authorize(grant)
            if op in ('ask', 'resume'):
                original = result
                result = {k: v for k, v in original.items() if k in RESULT_FIELDS}
                for key in ('skill_followup_error', 'semantic_followup_error'):
                    if original.get(key):
                        result[key] = True
            elif op == 'history':
                result = [{k: t[k] for k in ('request_id', 'question', 'answer', 'review_pending', 'answer_completion') if k in t}
                          for t in result]
            with self.db() as db:
                if op in ('ask', 'resume'):
                    self.remember(db, result.get('session_id'), result.get('request_id'), row['owner'], payload.get('session_id'))
                db.execute("UPDATE jobs SET state='done',result=? WHERE id=?", (canonical(result), row['id']))
        except Exception as error:
            detail = describe(error, phase[0])
            with self.db() as db:
                db.execute("UPDATE jobs SET state='interrupted',error=?,error_type=?,error_stage=? WHERE id=?",
                           (safe_error_code(error), detail['error_type'], detail['error_stage'], row['id']))
        return True


def handler(api):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def handle_request(self):
            try:
                from urllib.parse import parse_qs, urlsplit
                auth = self.headers.get('Authorization', '')
                if not auth.startswith('Bearer ') or len(auth) < 40:
                    raise PermissionError()
                actor = api.authenticate(auth[7:])
                url = urlsplit(self.path)
                if self.command == 'GET' and url.path == '/v2/health':
                    result, code = api.health(actor), 200
                elif self.command == 'POST' and url.path == '/v2/jobs':
                    size = int(self.headers.get('Content-Length', '0'))
                    if not 0 < size <= 65536 or self.headers.get('Transfer-Encoding'):
                        raise ValueError()
                    result, code = {'job_id': api.submit(actor, json.loads(self.rfile.read(size)))}, 202
                elif self.command == 'GET' and url.path.startswith('/v2/jobs/'):
                    result, code = api.get(actor, url.path.rsplit('/', 1)[-1], int(parse_qs(url.query).get('after', ['0'])[0])), 200
                else:
                    result, code = {'error': 'not_found'}, 404
            except Exception as error:
                safe = safe_error_code(error)
                if safe == 'formal_identity_unavailable':
                    result, code = {'error': safe}, 409
                elif isinstance(error, PermissionError) or safe in ('permission_denied', 'authorization_expired', 'identity_expired'):
                    result, code = {'error': 'permission_denied'}, 403
                elif isinstance(error, (ValueError, KeyError, TypeError)):
                    result, code = {'error': 'invalid_request'}, 400
                else:
                    result, code = {'error': 'service_unavailable'}, 503
            raw = canonical(result).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers(); self.wfile.write(raw)
        do_GET = handle_request
        do_POST = handle_request
    return Handler


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser()
    p.add_argument('--policy', required=True); p.add_argument('--port', type=int, default=8771)
    p.add_argument('--check', action='store_true')
    args = p.parse_args()
    api = MultiAPI(args.policy)
    if args.check:
        results = []
        try:
            for member in api.directory.entries()['members']:
                if not member['enabled']:
                    continue
                try:
                    api.health(Actor(**member['actor']))
                    results.append({'subject': api.resolve(Actor(**member['actor']))['subject'], 'ready': True})
                except Exception as error:
                    results.append({'subject': api.resolve(Actor(**member['actor']))['subject'], 'ready': False, 'error': safe_error_code(error)})
            ready = bool(results) and all(r['ready'] for r in results)
            print(canonical({'mode': 'multi_principal', 'ready': ready, 'principals': results, 'business_request_started': False}))
            return 0 if ready else 1
        finally:
            api.lock.close()
    stop = threading.Event()
    def work():
        while not stop.is_set():
            if not api.work():
                stop.wait(.2)
    server = ThreadingHTTPServer(('127.0.0.1', args.port), handler(api))
    worker = threading.Thread(target=work); worker.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close(); stop.set(); worker.join(); api.lock.close()
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        print(canonical({'startup_error_type': type(error).__name__, 'error': safe_error_code(error)}))
        raise SystemExit(1)
