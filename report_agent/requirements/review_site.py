"""Authenticated local candidate review; never executes queries or publishes files."""
import base64
import hashlib
import hmac
import html
import json
import re
import secrets
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .confirmation import ConfirmationStore
from .contracts import artifact_hash
from report_agent.presentation import validate_report_bundle

MAX_BODY = 65536


def _safe(value):
    # Only finite JSON is accepted at artifact loading. Remove private connection metadata.
    if isinstance(value, dict):
        return {k: _safe(v) for k, v in value.items() if not any(word in k.lower() for word in ('password', 'credential', 'secret', 'token', 'connection', 'dsn')) and k.lower() not in {'sql', 'query', 'parameters', 'params'}}
    if isinstance(value, list):
        return [_safe(v) for v in value]
    return value


def create_requirement_handler(candidate_path, confirmation_db, user=None, password=None, *, bundle_path=None, role_accounts=None):
    if role_accounts is None:
        if not user or not password or ':' in user:
            raise ValueError('Explicit authentication required')
        accounts = {user: {'password': password, 'role': 'manual', 'reviewer': None}}
    else:
        if not isinstance(role_accounts, dict) or not role_accounts:
            raise ValueError('Role accounts must be a nonempty mapping')
        accounts = role_accounts
        for username, account in accounts.items():
            if not isinstance(username, str) or not username or ':' in username or not isinstance(account,dict) or set(account) != {'password','role','reviewer'} or account['role'] not in {'finance','it'} or any(not isinstance(account[key],str) or not account[key].strip() for key in ('password','reviewer')):
                raise ValueError('Invalid role account')
    candidate = json.loads(Path(candidate_path).read_text(encoding='utf-8-sig'))
    if candidate.get('sha256') != artifact_hash(candidate):
        raise ValueError('Candidate fingerprint mismatch')
    for name in ('report_id', 'revision_id', 'requirement_sha256'):
        if not isinstance(candidate.get(name), str) or not candidate[name]:
            raise ValueError('Missing candidate binding')
    if not re.fullmatch('[0-9a-f]{64}', candidate['requirement_sha256']):
        raise ValueError('Invalid requirement fingerprint')
    questions = {}
    for question in candidate.get('questions', []):
        key = question.get('question_id')
        if key in questions or key not in {'report-finance', 'report-it'} or question.get('role') != key.removeprefix('report-') or question.get('scope') != 'report' or type(question.get('revision')) is not int or question['revision'] < 1:
            raise ValueError('Unsupported report question')
        questions[key] = question
    if not questions:
        raise ValueError('Candidate requires review questions')
    bundle_files = {}
    if bundle_path is not None:
        root = Path(bundle_path).resolve(strict=True)
        manifest = validate_report_bundle(root)
        for name, fingerprint in manifest['artifacts'].items():
            path = (root / name).resolve(strict=True)
            if path.parent != root or not path.is_file():
                raise ValueError('Bundle path escapes approved directory')
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != fingerprint:
                raise ValueError('Bundle artifact fingerprint mismatch')
            bundle_files[name] = data
        # Freeze validated bytes: serving never reopens arbitrary request paths.
    store = ConfirmationStore(confirmation_db)
    csrf = secrets.token_urlsafe(32)
    expected_auth = [(hashlib.sha256((name+':'+account['password']).encode()).digest(), dict(account)) for name,account in accounts.items()]
    binding = {key: candidate[key] for key in ('report_id', 'revision_id', 'requirement_sha256')}
    binding['candidate_sha256'] = candidate['sha256']

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def reply(self, status, content, content_type='text/html; charset=utf-8'):
            data = content if isinstance(content, bytes) else content.encode('utf-8')
            self.send_response(status)
            if status == 401:
                self.send_header('WWW-Authenticate', 'Basic realm="Requirement review", charset="UTF-8"')
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(data)

        def authenticated(self):
            try:
                value = self.headers.get('Authorization', '')
                scheme, raw = value.split(' ', 1)
                decoded = base64.b64decode(raw, validate=True)
                self.account = None
                supplied = hashlib.sha256(decoded).digest()
                for digest, account in expected_auth:
                    if hmac.compare_digest(supplied, digest) and scheme.lower() == 'basic':
                        self.account = account
                valid = self.account is not None
            except (ValueError, TypeError):
                valid = False
            if not valid:
                self.reply(401, 'Authentication required')
            return valid

        def do_GET(self):
            if not self.authenticated():
                return
            if self.path.startswith('/report/') and bundle_files:
                name = self.path[len('/report/'):] or 'index.html'
                if name in bundle_files:
                    content_type = {'.html':'text/html; charset=utf-8', '.css':'text/css; charset=utf-8', '.js':'text/javascript; charset=utf-8', '.csv':'text/csv; charset=utf-8', '.json':'application/json; charset=utf-8'}[Path(name).suffix]
                    self.reply(200, bundle_files[name], content_type)
                else:
                    self.reply(404, 'Not found')
                return
            if self.path != '/':
                self.reply(404, 'Not found')
                return
            esc = lambda value: html.escape(str(value), quote=True)
            summary = {key: candidate[key] for key in ('report_id', 'revision_id', 'fields', 'alternatives', 'joins', 'filters', 'formulas', 'missing', 'parameter_values', 'scope_bindings', 'planning_pending') if key in candidate}
            page = '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>候选方案审核</title></head><body><h1>候选方案审核</h1><p>候选提案不等于业务正确；按角色和题目保存意见，不执行查询。</p><pre>'+esc(json.dumps(_safe(summary), ensure_ascii=False, indent=2))+'</pre>'
            if bundle_files:
                page += '<p><a href="/report/">View explicitly bound static report</a>; snapshot preview does not establish business acceptance.</p>'
            page += '<p>Candidate SHA256: ' + esc(candidate['sha256']) + '</p>'
            if self.account['role'] == 'manual':
                page += '<p>Manual shared-account review: does not establish independent enterprise role approval.</p>'
            for key, question in questions.items():
                if self.account['role'] not in {'manual', question['role']}:
                    continue
                if question['role'] == 'it':
                    contract = candidate.get('query_contract', {})
                    public_contract = {name: contract[name] for name in ('source', 'source_expression', 'source_id', 'source_identity', 'source_identity_sha256', 'database', 'parameters', 'group_by', 'columns', 'projection_expressions', 'required_predicates', 'required_joins', 'order_by', 'distinct', 'business_top') if name in contract}
                    if 'parameters' in public_contract:
                        public_contract['parameters'] = {name: {k:v for k,v in declaration.items() if k in {'type', 'nullable'}} for name,declaration in public_contract['parameters'].items()}
                    page += '<h3>Frozen query scope (IT)</h3><pre>' + esc(json.dumps(_safe(public_contract), ensure_ascii=False, indent=2)) + '</pre>'
                values = dict(binding, csrf_token=csrf, question_id=key, question_revision=question['revision'], role=question['role'], scope='report', idempotency_key=secrets.token_urlsafe(24))
                page += '<section><h2>'+esc(key)+'</h2><p>'+esc(question.get('text', '确认本题范围'))+'</p><form method="post" action="/answer">'
                page += ''.join(f'<input type="hidden" name="{esc(k)}" value="{esc(v)}">' for k,v in values.items())
                page += '<label>审核人<input name="reviewer" value="'+esc(self.account['reviewer'] or '')+'" '+('readonly ' if self.account['reviewer'] else '')+'required maxlength="200"></label><label>意见<select name="decision"><option value="needs_explanation">需说明</option><option value="accepted">确认</option><option value="rejected">否定</option></select></label><label>说明<textarea name="notes" maxlength="10000"></textarea></label><button type="submit">保存本题意见</button></form></section>'
            saved = store.snapshot(**binding, question_versions={key:q['revision'] for key,q in questions.items()})
            page += '<h2>已保存历史意见</h2><pre>'+esc(json.dumps(saved['answers'], ensure_ascii=False, indent=2))+'</pre><a href="/">重新查看</a></body></html>'
            self.reply(200, page)

        def do_POST(self):
            if not self.authenticated():
                return
            if self.path != '/answer':
                self.reply(404, 'Not found'); return
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= MAX_BODY or self.headers.get('Transfer-Encoding'):
                    self.reply(413, 'Body exceeds limit'); return
                raw = self.rfile.read(length).decode('utf-8')
                origin = self.headers.get('Origin')
                expected_origin = 'http://' + self.headers.get('Host', '')
                if origin and origin != expected_origin:
                    self.reply(403, 'Origin rejected'); return
                if self.headers.get('Sec-Fetch-Site') not in (None, 'same-origin', 'none'):
                    self.reply(403, 'Cross-site request rejected'); return
                kind = self.headers.get('Content-Type', '').split(';')[0]
                if kind == 'application/json':
                    def unique(pairs):
                        result = {}
                        for key, value in pairs:
                            if key in result: raise ValueError('Duplicate key')
                            result[key] = value
                        return result
                    payload = json.loads(raw, object_pairs_hook=unique)
                elif kind == 'application/x-www-form-urlencoded':
                    form = parse_qs(raw, keep_blank_values=True, max_num_fields=20)
                    if any(len(v) != 1 for v in form.values()): raise ValueError('Duplicate form value')
                    payload = {key:v[0] for key,v in form.items()}
                    payload['question_revision'] = int(payload.get('question_revision', '0'))
                    payload['scope'] = [payload.get('scope')]
                else:
                    self.reply(415, 'Unsupported content type'); return
                if not isinstance(payload, dict): raise ValueError('Object required')
                if not isinstance(payload.get('csrf_token'), str) or not hmac.compare_digest(payload['csrf_token'], csrf):
                    self.reply(403, 'CSRF rejected'); return
                allowed = set(binding) | {'csrf_token','question_id','question_revision','role','scope','reviewer','decision','notes','idempotency_key'}
                if set(payload) != allowed or any(payload.get(key) != value for key,value in binding.items()):
                    raise ValueError('Candidate binding mismatch')
                if self.account['role'] != 'manual' and (payload.get('role') != self.account['role'] or payload.get('reviewer') != self.account['reviewer']):
                    self.reply(403, 'Authenticated role or reviewer mismatch'); return
                question = questions.get(payload['question_id'])
                if question is None or type(payload['question_revision']) is not int or payload['question_revision'] != question['revision'] or payload['role'] != question['role'] or payload['scope'] != ['report']:
                    raise ValueError('Question binding mismatch')
                if any(not isinstance(payload[key],str) or len(payload[key]) > limit for key,limit in [('reviewer',200),('notes',10000),('idempotency_key',200)]):
                    raise ValueError('Invalid answer text')
                record = store.append_answer(**{k:v for k,v in payload.items() if k != 'csrf_token'})
                self.reply(200, '意见已持久保存。<a href="/">查看已保存意见</a>')
            except (ValueError, KeyError, TypeError, UnicodeError):
                self.reply(400, 'Invalid or conflicting answer')

    return Handler
