import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import patch

from backend_connection_api import private_json
from gateway import Actor, Gateway
from multi_backend_api import MultiAPI, handler
from multi_http_bridge import MultiHTTP
from multi_identity import MultiDirectory, subject_for, validate_backend_identity
from prepare_multi_api import prepare
from result_status import FormalIdentityRequired
from task_api import Tasks


class Backend:
    """Synthetic backend with true subject ownership; never company/model calls."""
    def __init__(self):
        self.calls = []
        self.sessions = {}
        self.denied = set()
        self.shared_session = None
        self.after_answer = None

    def authorize(self, grant):
        if grant['subject'] in self.denied:
            raise FormalIdentityRequired('synthetic_missing_backend_identity')
        actual = {'subject': grant['subject'], 'role': grant['role'], 'read_only': True,
                  'org_code': grant['company'], 'department_id': grant['department'],
                  'data_scope': 'all_data' if grant['role'] == 'admin' else 'company_department'}
        validate_backend_identity(actual, grant)
        return actual

    def health(self):
        return {'mock': True, 'business_request_started': False}

    def call(self, op, args, grant, emit):
        self.authorize(grant)
        self.calls.append((op, copy.deepcopy(args), grant['subject']))
        self_test = args['subject'] == grant['subject'] and args['subject'] != 'local-test:ADMIN'
        if not self_test:
            raise AssertionError('shared_backend_subject')
        sid = args.get('session_id') or self.shared_session or uuid.uuid4().hex
        if sid in self.sessions and self.sessions[sid]['owner'] != grant['subject']:
            # A deliberate malformed backend response is tested at the API boundary.
            if not self.shared_session:
                raise PermissionError()
        if op == 'history':
            if self.sessions[sid]['owner'] != grant['subject']:
                raise PermissionError()
            return self.sessions[sid]['turns']
        if op == 'pending':
            return {'skills': [], 'semantics': []}
        rid = args.get('request_id') or uuid.uuid4().hex
        question = args.get('question', '/resume')
        answer = 'synthetic: ' + question
        self.sessions.setdefault(sid, {'owner': grant['subject'], 'turns': []})
        self.sessions[sid]['turns'].append({'question': question, 'answer': answer, 'request_id': rid})
        ids = {'session_id': sid, 'request_id': rid}
        emit(dict(ids, type='answer', answer=answer, diagnostic='SECRET_DIAGNOSTIC'))
        if self.after_answer:
            self.after_answer()
        emit(dict(ids, type='table_export', table_id='synthetic', complete=True,
                  columns=['code', 'value'], rows=[['001', 0], ['002', None]], total_rows=2, mock=True))
        emit(dict(ids, type='skill_suggestion', proposal={'id': 'proposal-' + rid, 'title': 'synthetic suggestion'}))
        return dict(ids, status='success', answer=answer, diagnostic='SECRET_DIAGNOSTIC')


class MultiTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.actors = [Actor('synthetic-tenant', 'synthetic-app', name) for name in ('one', 'two', 'three')]
        self.directory = {'schema_version': 1, 'version': 'v1', 'valid_until': '2099-01-01T00:00:00Z',
                          'members': [{'actor': vars(a), 'role': 'admin', 'company': None,
                                       'department_id': 'real-org-dept', 'backend_department': None, 'enabled': True}
                                      for a in self.actors]}
        self.write('source.json', self.directory)
        prepare(self.root / 'source.json', self.root / 'deployment', self.root / 'backend')
        self.folder = self.root / 'deployment'
        self.backend = Backend()
        self.api = MultiAPI(self.folder / 'multi-policy.json', self.backend)
        self.addCleanup(self.api.lock.close)
        self.addCleanup(self.temp.cleanup)
        self.client = MultiHTTP(self.folder / 'multi-client.json')

    def write(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value))
        path.chmod(0o600)

    def change_directory(self, change):
        path = self.folder / 'directory.json'
        value = private_json(path)
        change(value)
        path.write_text(json.dumps(value)); path.chmod(0o600)

    def payload(self, question='synthetic question', **kw):
        return dict(nonce=str(uuid.uuid4()), operation='ask', question=question, **kw)

    def ask(self, index=0, **kwargs):
        actor = self.actors[index]
        job = self.api.submit(actor, self.payload(**kwargs)); self.api.work()
        return job, self.api.get(actor, job)

    def bridge(self):
        def request(actor, path, payload=None):
            if path == '/v2/health':
                return self.api.health(actor)
            if payload is not None:
                job = self.api.submit(actor, payload); self.api.work()
                return {'job_id': job}
            job = path.split('/')[3].split('?')[0]
            return self.api.get(actor, job, int(path.split('after=')[1]))
        self.client.request = request
        return self.client

    def test_three_admins_use_different_backend_subjects_and_sessions(self):
        results = [self.ask(i) for i in range(3)]
        self.assertEqual(len({r['result']['session_id'] for _, r in results}), 3)
        self.assertEqual(len({call[1]['subject'] for call in self.backend.calls}), 3)
        for i, (job, result) in enumerate(results):
            self.assertEqual(result['state'], 'done')
            self.assertNotIn('SECRET_DIAGNOSTIC', json.dumps(result))
            for other in self.actors:
                if other != self.actors[i]:
                    with self.assertRaises(PermissionError):
                        self.api.get(other, job)

    def test_foreign_history_pending_resume_and_ask_session_rejected(self):
        _, first = self.ask()
        sid, rid = first['result']['session_id'], first['result']['request_id']
        before = len(self.backend.calls)
        for op in ('ask', 'history', 'pending', 'resume'):
            p = self.payload(session_id=sid, request_id=rid); p['operation'] = op
            with self.assertRaises(PermissionError):
                self.api.submit(self.actors[1], p)
        self.assertEqual(len(self.backend.calls), before)

    def test_same_nonce_is_idempotent_per_actor_not_global(self):
        p = self.payload()
        one = self.api.submit(self.actors[0], p)
        self.assertEqual(one, self.api.submit(self.actors[0], p))
        two = self.api.submit(self.actors[1], p)
        self.assertNotEqual(one, two)
        altered = dict(p, question='changed')
        with self.assertRaises(ValueError):
            self.api.submit(self.actors[0], altered)

    def test_payload_cannot_supply_role_actor_subject_or_path(self):
        for key in ('role', 'actor', 'subject', 'department_id', 'file_path'):
            with self.assertRaises(ValueError):
                self.api.submit(self.actors[0], dict(self.payload(), **{key: 'untrusted'}))

    def test_tokens_bind_exact_tenant_application_and_user(self):
        for i, entry in enumerate(self.client.config['principals']):
            self.assertEqual(self.api.authenticate(entry['token']), self.actors[i])
        with self.assertRaises(PermissionError):
            self.api.authenticate('x' * 48)
        for actor in (Actor('wrong', 'synthetic-app', 'one'), Actor('synthetic-tenant', 'wrong', 'one'), Actor('synthetic-tenant', 'synthetic-app', 'unknown')):
            with self.assertRaises(PermissionError):
                self.api.resolve(actor)

    def test_revocation_blocks_queue_results_and_delivery_events(self):
        done, _ = self.ask()
        queued = self.api.submit(self.actors[0], self.payload())
        before = len(self.backend.calls)
        self.change_directory(lambda p: p['members'][0].update(enabled=False))
        with self.assertRaises(PermissionError):
            self.api.get(self.actors[0], done)
        self.api.work()
        self.assertEqual(len(self.backend.calls), before)
        with self.api.db() as db:
            self.assertEqual(db.execute('SELECT state FROM jobs WHERE id=?', (queued,)).fetchone()[0], 'interrupted')

    def test_backend_revocation_blocks_existing_results_and_new_asks(self):
        job, _ = self.ask()
        self.backend.denied.add(subject_for(self.actors[0]))
        for operation in (lambda: self.api.get(self.actors[0], job), lambda: self.api.submit(self.actors[0], self.payload())):
            with self.assertRaises(FormalIdentityRequired):
                operation()

    def test_missing_backend_capability_never_starts_business(self):
        self.backend.denied.add(subject_for(self.actors[0]))
        with self.assertRaises(FormalIdentityRequired):
            self.api.health(self.actors[0])
        with self.assertRaises(FormalIdentityRequired):
            self.api.submit(self.actors[0], self.payload())
        self.assertEqual(self.backend.calls, [])

    def test_backend_cannot_reuse_another_principals_session(self):
        _, result = self.ask()
        self.backend.shared_session = result['result']['session_id']
        job = self.api.submit(self.actors[1], self.payload()); self.api.work()
        result = self.api.get(self.actors[1], job)
        self.assertEqual(result['state'], 'interrupted')
        self.assertEqual(result['events'], [])
        self.assertIsNone(result['result'])

    def test_mid_request_directory_change_stops_events_and_old_results(self):
        self.backend.after_answer = lambda: self.change_directory(lambda p: p['members'][0].update(enabled=False))
        job = self.api.submit(self.actors[0], self.payload()); self.api.work()
        with self.assertRaises(PermissionError):
            self.api.get(self.actors[0], job)
        with self.api.db() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events WHERE job=?', (job,)).fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT state FROM jobs WHERE id=?', (job,)).fetchone()[0], 'interrupted')

    def test_shared_admin_and_company_only_employee_rejected(self):
        expected = self.api.resolve(self.actors[0])
        with self.assertRaises(FormalIdentityRequired):
            validate_backend_identity({'subject': 'local-test:ADMIN', 'role': 'admin', 'data_scope': 'all_data'}, expected)
        employee = dict(expected, role='employee', company='DEMO01', department='finance')
        for actual in ({'subject': employee['subject'], 'role': 'admin', 'data_scope': 'all_data'},
                       {'subject': employee['subject'], 'role': 'employee', 'org_code': 'DEMO01', 'department_id': 'finance', 'data_scope': 'company'}):
            with self.assertRaises(FormalIdentityRequired):
                validate_backend_identity(actual, employee)

    def test_employee_exact_company_and_department_are_required(self):
        self.change_directory(lambda p: p['members'][0].update(role='employee', company='DEMO03', backend_department='sales'))
        _, result = self.ask()
        self.assertEqual(result['state'], 'done')
        self.assertEqual(self.backend.calls[-1][1]['department_id'], 'sales')
        grant = self.api.resolve(self.actors[0])
        with self.assertRaises(FormalIdentityRequired):
            validate_backend_identity({'subject': grant['subject'], 'role': 'employee', 'org_code': 'DEMO01', 'department_id': 'sales', 'data_scope': 'company_department'}, grant)

    def test_gateway_sessions_cards_and_files_are_actor_owned(self):
        bridge = self.bridge()
        gateway = Gateway(self.folder / 'gateway.sqlite', self.api.directory)
        results = []
        for i, actor in enumerate(self.actors):
            tasks = Tasks(gateway, actor)
            job = tasks.submit('synthetic-' + str(i), 'same-event', conversation='same-chat')
            gateway.work(bridge)
            results.append((job, tasks.get(job)))
        self.assertEqual(len({result['session_id'] for _, result in results}), 3)
        for i, (job, result) in enumerate(results):
            self.assertEqual(result['state'], 'done')
            self.assertEqual(len(result['files']), 2)
            for j, actor in enumerate(self.actors):
                if i == j:
                    continue
                with self.assertRaises(PermissionError):
                    Tasks(gateway, actor).get(job)
                with self.assertRaises(PermissionError):
                    gateway.files.owned(result['files'][0]['file_id'], results[j][0])
        with gateway.db() as db:
            token = db.execute('SELECT token FROM actions WHERE job=?', (results[0][0],)).fetchone()[0]
        rejected = Tasks(gateway, self.actors[1]).submit('', 'foreign-card', conversation='same-chat', token=token)
        self.assertIn('失效', Tasks(gateway, self.actors[1]).get(rejected)['events'][0]['text'])
        follow = Tasks(gateway, self.actors[0]).submit('follow-up', 'follow', conversation='same-chat')
        gateway.work(bridge)
        self.assertEqual(Tasks(gateway, self.actors[0]).get(follow)['session_id'], results[0][1]['session_id'])

    def test_prepare_private_and_refuses_rebind(self):
        data = private_json(self.folder / 'multi-client.json')
        self.assertEqual(len(data['principals']), 3)
        self.assertEqual((self.folder / 'multi-client.json').stat().st_mode & 0o777, 0o600)
        before = (self.folder / 'multi-client.json').read_bytes()
        with self.assertRaises(ValueError):
            prepare(self.root / 'source.json', self.folder, self.root / 'backend')
        self.assertEqual(before, (self.folder / 'multi-client.json').read_bytes())

    def test_expired_or_duplicate_directory_is_rejected(self):
        self.change_directory(lambda p: p.update(valid_until='2000-01-01T00:00:00Z'))
        with self.assertRaises(PermissionError):
            self.api.resolve(self.actors[0])
        self.change_directory(lambda p: p.update(valid_until='2099-01-01T00:00:00Z', members=p['members'] + [p['members'][0]]))
        with self.assertRaises(ValueError):
            self.api.resolve(self.actors[0])

    def test_backend_http_failure_does_not_resubmit_ask(self):
        bridge = self.bridge()
        calls = []
        def request(actor, path, payload=None):
            calls.append(path)
            raise TimeoutError()
        bridge.request = request
        with self.assertRaises(TimeoutError):
            bridge.ask('question', self.api.resolve(self.actors[0]), self.actors[0], None, False, lambda event: None)
        self.assertEqual(calls, ['/v2/jobs'])

    def test_original_identity_rejection_in_separate_process_never_imports_agent(self):
        from multi_backend import IndependentBackend
        from result_status import BackendCallError
        import os, sys
        backend = self.root / 'synthetic-original-backend'
        (backend / '.venv/bin').mkdir(parents=True)
        os.symlink(sys.executable, backend / '.venv/bin/python')
        package = backend / 'src/wenshu/v2'
        package.mkdir(parents=True)
        (package.parent / '__init__.py').touch(); (package / '__init__.py').touch()
        (package / 'context.py').write_text(
            'class Denied(Exception):\n    code="permission_denied"\n'
            'def identity(subject, department_id=None):\n'
            '    if subject != "local-test:ADMIN": raise Denied()\n'
            '    return {"subject": subject, "role":"admin", "data_scope":"all_data"}\n')
        sentinel = backend / 'agent-imported'
        (package / 'agent.py').write_text('from pathlib import Path\nPath(' + repr(str(sentinel)) + ').touch()\n')
        bridge = IndependentBackend(backend)
        with self.assertRaises(BackendCallError) as caught:
            bridge.authorize(self.api.resolve(self.actors[0]))
        self.assertEqual(caught.exception.code, 'formal_identity_unavailable')
        self.assertFalse(sentinel.exists())

    def test_backend_revocation_during_upload_prevents_file_message_and_cache(self):
        from types import SimpleNamespace
        from bot import Transport
        from multi_http_bridge import MultiClientDirectory
        bridge = self.bridge()
        route = bridge.request
        with patch.object(MultiHTTP, 'request', lambda client, actor, path, payload=None: route(actor, path, payload)):
            gateway = Gateway(self.folder / 'delivery.sqlite', MultiClientDirectory(self.folder / 'multi-client.json'))
            job = Tasks(gateway, self.actors[0]).submit('synthetic', 'upload-event')
            gateway.work(bridge)
            with gateway.db() as db:
                db.execute("UPDATE outbox SET receipt='existing' WHERE job=? AND message_kind<>'file'", (job,))
            uploads = []
            def upload(request):
                uploads.append('upload')
                self.backend.denied.add(subject_for(self.actors[0]))
                return SimpleNamespace(success=lambda: True, data=SimpleNamespace(file_key='synthetic-private-key'))
            def send(request):
                self.fail('backend-revoked user must not receive an uploaded file')
            sdk = SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(
                file=SimpleNamespace(create=upload), message=SimpleNamespace(create=send))))
            now = [1000.0]; gateway.clock = lambda: now[0]
            gateway.send(Transport(sdk, gateway.files, self.actors[0].app, gateway))
            self.assertEqual(uploads, ['upload'])
            now[0] += 10
            while gateway.send(None):
                pass
            with gateway.db() as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM file_uploads').fetchone()[0], 0)
                self.assertEqual({row[0] for row in db.execute("SELECT receipt FROM outbox WHERE job=? AND message_kind='file'", (job,))}, {'authorization_changed'})

    def test_safe_diagnostics_never_persist_exception_text_or_attributes(self):
        def fail(*args):
            error = TypeError('SENSITIVE_MESSAGE')
            error.error_stage = 'SENSITIVE_ATTRIBUTE'
            error.error_type = 'SENSITIVE_ATTRIBUTE'
            raise error
        self.backend.call = fail
        job, result = self.ask()
        self.assertEqual(result['error_type'], 'TypeError')
        self.assertEqual(result['error_stage'], 'api_dispatch')
        self.assertNotIn('SENSITIVE', json.dumps(result))

    def test_child_business_failure_reports_class_and_phase_without_message(self):
        from multi_backend import IndependentBackend
        from multi_diagnostics import DiagnosticBackendError
        import os, sys
        root = self.root / 'synthetic-error-backend'
        (root / '.venv/bin').mkdir(parents=True)
        os.symlink(sys.executable, root / '.venv/bin/python')
        package = root / 'src/wenshu/v2'; package.mkdir(parents=True)
        (package.parent / '__init__.py').touch(); (package / '__init__.py').touch()
        (package / 'context.py').write_text('class Memory: pass\n'
            'def identity(subject, department_id=None):\n'
            '    return {"subject": subject, "role": "admin", "data_scope": "all_data"}\n')
        (package / 'agent.py').write_text('def ask(**kwargs):\n    raise TypeError("SENSITIVE_MESSAGE")\n')
        grant = self.api.resolve(self.actors[0])
        bridge = IndependentBackend(root)
        probe = bridge.diagnose(grant)
        self.assertTrue(probe['identity_stable'])
        self.assertFalse(probe['business_request_started'])
        with self.assertRaises(DiagnosticBackendError) as caught:
            bridge.call('ask', {'subject': grant['subject'], 'department_id': grant['department'], 'session_id': None}, grant, lambda event: None)
        self.assertEqual(caught.exception.error_stage, 'backend_dispatch')
        self.assertEqual(caught.exception.error_type, 'TypeError')
        self.assertNotIn('SENSITIVE', str(caught.exception))

    def test_existing_job_database_migrates_without_replaying_jobs(self):
        job, first = self.ask()
        self.api.lock.close()
        with self.api.db() as db:
            db.execute('ALTER TABLE jobs DROP COLUMN error_type')
            db.execute('ALTER TABLE jobs DROP COLUMN error_stage')
        reopened = MultiAPI(self.folder / 'multi-policy.json', self.backend)
        try:
            self.assertEqual(reopened.get(self.actors[0], job)['result'], first['result'])
            before = len(self.backend.calls)
            self.assertFalse(reopened.work())
            self.assertEqual(len(self.backend.calls), before)
            new_job = reopened.submit(self.actors[1], self.payload())
            reopened.work()
            self.assertEqual(reopened.get(self.actors[1], new_job)['state'], 'done')
        finally:
            reopened.lock.close()

    def test_progress_before_session_creation_is_saved_then_request_binds_to_real_session(self):
        original = self.backend.call
        rid = uuid.uuid4().hex
        def early(op, args, grant, emit):
            emit({'type': 'progress', 'request_id': rid, 'session_id': None, 'message': 'synthetic early progress'})
            def same_request(event):
                event['request_id'] = rid
                emit(event)
            result = original(op, args, grant, same_request)
            result['request_id'] = rid
            return result
        self.backend.call = early
        job, result = self.ask()
        self.assertEqual(result['state'], 'done')
        self.assertIsNone(result['events'][0]['event']['session_id'])
        self.assertEqual(result['events'][0]['event']['type'], 'progress')
        sid = result['result']['session_id']
        with self.api.db() as db:
            row = db.execute('SELECT session,owner FROM requests WHERE id=?', (rid,)).fetchone()
            self.assertEqual(row['session'], sid)
        with self.assertRaises(PermissionError):
            self.api.submit(self.actors[1], dict(nonce=str(uuid.uuid4()), operation='resume', session_id=sid, request_id=rid))

    def test_sessionless_request_is_owner_bound_not_resumable_and_cannot_be_stolen(self):
        from authorization import canonical
        owner = canonical(vars(self.actors[0])); other = canonical(vars(self.actors[1]))
        rid = uuid.uuid4().hex
        with self.api.db() as db:
            self.api.remember(db, None, rid, owner, None)
            self.assertIsNone(db.execute('SELECT session FROM requests WHERE id=?', (rid,)).fetchone()[0])
        with self.api.db() as db:
            with self.assertRaises(PermissionError):
                self.api.remember(db, None, rid, other, None)
        with self.api.db() as db:
            with self.assertRaises(PermissionError):
                self.api.remember(db, uuid.uuid4().hex, rid, other, None)
        with self.api.db() as db:
            with self.assertRaises(ValueError):
                self.api.remember(db, None, 'not-a-request-uuid', owner, None)


if __name__ == '__main__':
    unittest.main()
