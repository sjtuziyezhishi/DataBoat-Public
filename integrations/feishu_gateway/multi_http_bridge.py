"""Transport principals come from verified Feishu events, never message text."""
import json
from pathlib import Path
import time
import uuid
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, ProxyHandler

from authorization import canonical
from backend_connection_api import private_json
from backend_http_bridge import NoRedirect
from gateway import Actor
from multi_identity import MultiDirectory, subject_for
from result_status import BackendCallError, FormalIdentityRequired


class MultiHTTP:
    def __init__(self, path):
        self.path = Path(path).absolute()
        self.config = private_json(self.path)
        c = self.config
        if set(c) != {'schema_version', 'url', 'directory', 'principals'} or c['schema_version'] != 2:
            raise ValueError('invalid_multi_client')
        url = urlsplit(c['url'])
        if (url.scheme != 'http' or url.hostname != '127.0.0.1' or not url.port or url.username
                or url.password or url.path not in ('', '/') or url.query or url.fragment):
            raise ValueError('loopback_only')
        seen, tokens = set(), set()
        for item in c['principals']:
            if set(item) != {'actor', 'token'} or len(item['token']) < 32:
                raise ValueError('invalid_principal')
            actor = Actor(**item['actor'])
            key = canonical(vars(actor))
            if key in seen or item['token'] in tokens:
                raise ValueError('duplicate_principal_or_token')
            seen.add(key); tokens.add(item['token'])
        self.directory = MultiDirectory(self.path.parent / c['directory'])
        self.http = build_opener(ProxyHandler({}), NoRedirect())

    def resolve(self, actor):
        if private_json(self.path) != self.config:
            raise PermissionError('client_changed_restart_required')
        if not any(item['actor'] == vars(actor) for item in self.config['principals']):
            raise PermissionError('unbound_actor')
        return self.directory.resolve(actor)

    def request(self, actor, path, payload=None):
        self.resolve(actor)
        token = next(item['token'] for item in self.config['principals'] if item['actor'] == vars(actor))
        req = Request(self.config['url'].rstrip('/') + path,
                      data=None if payload is None else json.dumps(payload, ensure_ascii=False).encode(),
                      headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
        try:
            with self.http.open(req, timeout=30) as response:
                return json.load(response)
        except HTTPError as error:
            if error.code == 409:
                raise BackendCallError('formal_identity_unavailable') from None
            if error.code == 403:
                raise PermissionError('backend_permission_denied') from None
            raise BackendCallError('backend_error') from None

    def health(self):
        results = []
        for entry in self.config['principals']:
            actor = Actor(**entry['actor'])
            try:
                self.resolve(actor)
            except PermissionError:
                continue
            results.append(self.request(actor, '/v2/health'))
        if not results:
            raise PermissionError('no_active_principals')
        return {'mode': 'multi_principal', 'principals_checked': len(results), 'business_request_started': False}

    def actor_for(self, grant):
        matches = [Actor(**entry['actor']) for entry in self.config['principals']
                   if subject_for(Actor(**entry['actor'])) == grant['subject']]
        if len(matches) != 1 or self.resolve(matches[0]) != grant:
            raise PermissionError('grant_not_current')
        return matches[0]

    def call(self, operation, grant, actor, session, emit=lambda value: None, **kwargs):
        if isinstance(actor, str):
            actor = Actor(**json.loads(actor))
        if self.resolve(actor) != grant:
            raise PermissionError('grant_not_current')
        payload = dict(nonce=str(uuid.uuid4()), operation=operation, session_id=session, **kwargs)
        job = self.request(actor, '/v2/jobs', payload)['job_id']
        cursor = 0
        while True:
            if self.resolve(actor) != grant:
                raise PermissionError('grant_not_current')
            result = self.request(actor, '/v2/jobs/' + job + '?after=' + str(cursor))
            for item in result['events']:
                if self.resolve(actor) != grant:
                    raise PermissionError('grant_not_current')
                emit(item['event']); cursor = item['cursor']
            if result['state'] in ('done', 'interrupted') and len(result['events']) < 100:
                if result['state'] == 'interrupted':
                    raise BackendCallError(result.get('error') or 'backend_error')
                return result['result']
            time.sleep(.2)

    def ask(self, question, grant, actor, session, progress, emit):
        return self.call('ask', grant, actor, session, emit, question=question, progress=progress)

    def history(self, grant, session):
        return self.call('history', grant, self.actor_for(grant), session) if session else []

    def pending(self, grant, session):
        return self.call('pending', grant, self.actor_for(grant), session) if session else {'skills': [], 'semantics': []}

    def resume(self, request_id, grant, actor, session, progress, emit):
        return self.call('resume', grant, actor, session, emit, request_id=request_id, progress=progress)


class MultiClientDirectory:
    def __init__(self, path):
        self.path = path

    def resolve(self, actor):
        client = MultiHTTP(self.path)
        grant = client.resolve(actor)
        # Recheck backend authorization for submission and every queued delivery,
        # including the authorization check after an attachment upload.
        try:
            client.request(actor, '/v2/health')
        except BackendCallError as error:
            if error.code == 'formal_identity_unavailable':
                raise FormalIdentityRequired('backend_identity_not_ready') from None
            raise PermissionError('backend_authorization_unavailable') from None
        if client.resolve(actor) != grant:
            raise PermissionError('authorization_changed')
        return grant
