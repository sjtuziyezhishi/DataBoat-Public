"""Human review portal: authenticated artifacts and durable partial review.

This service never connects to enterprise business databases.
"""
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from http.cookies import SimpleCookie
from contextlib import closing
import json, hashlib, hmac, secrets, time, os, sqlite3, mimetypes, gzip
from urllib.parse import unquote, parse_qs, urlsplit
from dataclasses import dataclass, field
from typing import Mapping
from html import escape
from report_agent.review.versions import registered_review_candidate

@dataclass(frozen=True)
class ReviewPortalConfig:
    """Application files and in-memory login settings; no business DB access."""
    root: Path
    database: Path
    user: str
    password: str = field(repr=False)
    secret: str = field(repr=False)
    session_seconds: int = 30 * 86400

    def __post_init__(self):
        if type(self.session_seconds) is not int or not 0 < self.session_seconds <= 365 * 86400:
            raise ValueError('Review session duration must be between 1 second and 365 days')

    @classmethod
    def from_env(cls, env: Mapping[str, str]):
        return cls(root=Path(env['REVIEW_ROOT']), database=Path(env['REVIEW_DB']), user=env['REVIEW_USER'], password=env['REVIEW_PASSWORD'], secret=env['REVIEW_SECRET'], session_seconds=int(env.get('REVIEW_SESSION_SECONDS', 30 * 86400)))

def create_handler(config: ReviewPortalConfig):
    """Create an independent portal handler while preserving existing reviews."""
    ROOT = Path(config.root).resolve()
    MANIFEST = json.loads((ROOT / 'manifest.json').read_text(encoding='utf-8'))
    SECRET = config.secret.encode()
    (USER, PASSWORD) = (config.user, config.password)
    DB = str(config.database)
    with closing(sqlite3.connect(DB)) as connection:
        connection.execute('CREATE TABLE IF NOT EXISTS reviews(id INTEGER PRIMARY KEY,created_at TEXT,candidate TEXT,cpt_sha256 TEXT,payload TEXT)')
        connection.execute('CREATE TABLE IF NOT EXISTS clarifications(id INTEGER PRIMARY KEY,created_at TEXT,source_sha256 TEXT,audience TEXT,payload TEXT)')
        connection.commit()

    def sign(s):
        return hmac.new(SECRET, s.encode(), hashlib.sha256).hexdigest()

    class Handler(BaseHTTPRequestHandler):

        def audience(self):
            value = parse_qs(urlsplit(self.path).query).get('audience', [''])[0]
            return value if value in ('finance', 'it') else ''

        def log_message(self, *a):
            pass

        def reply(self, status, body, ctype='text/html; charset=utf-8', headers=None):
            if isinstance(body, str):
                body = body.encode()
            headers = dict(headers or {})
            if len(body) > 1024 and 'gzip' in self.headers.get('Accept-Encoding', ''):
                body = gzip.compress(body)
                headers['Content-Encoding'] = 'gzip'
                headers['Vary'] = 'Accept-Encoding'
            self.send_response(status)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
            self.send_header('Referrer-Policy', 'no-referrer')
            for (k, v) in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def session(self):
            try:
                ck = SimpleCookie(self.headers.get('Cookie', ''))
                v = ck['m1_review'].value
                (expiry, nonce, sig) = v.split('.')
                return v if int(expiry) > time.time() and hmac.compare_digest(sig, sign(expiry + '.' + nonce)) else None
            except Exception:
                return None

        def body(self):
            n = int(self.headers.get('Content-Length', '0'))
            if not 0 < n <= 65536:
                raise ValueError('请求过大或为空')
            return self.rfile.read(n)

        def do_GET(self):
            path = unquote(urlsplit(self.path).path)
            if path == '/health':
                return self.reply(200, 'ok', 'text/plain')
            if path == '/login':
                title = 'M1 公司审核'
                try:
                    value = json.loads((ROOT / 'build-manifest.json').read_text(encoding='utf8')).get('title')
                    if isinstance(value, str) and value.strip():
                        title = value
                except (OSError, ValueError, TypeError):
                    pass
                body = '<meta charset="utf-8"><title>M1 公司审核登录</title><h1>M1 公司审核</h1><p>请使用项目组提供的审核账号。</p><form method="post" action="/login"><label>账号 <input name="username" autocomplete="username"></label><br><label>密码 <input name="password" type="password" autocomplete="current-password"></label><br><button>登录</button></form>'
                body = body.replace('M1 公司审核', escape(title))
                if self.audience():
                    body = body.replace('action="/login"', 'action="/login?audience=' + self.audience() + '"')
                return self.reply(200, body)
            session = self.session()
            if not session:
                if path in ('/csrf', '/stage-reviews'):
                    return self.reply(401, json.dumps({'error': '登录已过期，请重新登录；答复尚未提交。', 'code': 'session_expired'}), 'application/json')
                return self.reply(303, '', headers={'Location': '/login' + ('?audience=' + self.audience() if self.audience() else '')})
            if path == '/csrf':
                return self.reply(200, json.dumps({'csrf': sign('csrf:' + session)}), 'application/json')
            if path == '/stage-reviews':
                audience = self.audience()
                if not audience:
                    return self.reply(400, '{"error":"请选择财务或IT入口"}', 'application/json')
                current = json.loads((ROOT / 'delivery-scope.json').read_text())['current_cpt_sha256']
                requested = parse_qs(urlsplit(self.path).query).get('cpt_sha256', [''])[0]
                key = parse_qs(urlsplit(self.path).query).get('candidate_key', ['original-live'])[0]
                if key != 'original-live':
                    identity = registered_review_candidate(ROOT, key, requested)
                    if not identity:
                        return self.reply(409, '{"error":"候选版本不匹配"}', 'application/json')
                    current = identity[1]
                if requested != current:
                    return self.reply(409, '{"error":"报表版本已更新，请刷新"}', 'application/json')
                question = parse_qs(urlsplit(self.path).query).get('question_id', [''])[0]
                kind = parse_qs(urlsplit(self.path).query).get('review_kind', [''])[0]
                if kind and (kind != 'whole_report' or question):
                    return self.reply(400, '{"error":"审核类型不匹配"}', 'application/json')
                revision = ''
                if question:
                    try:
                        revision = json.loads((ROOT / 'review-questions.json').read_text(encoding='utf-8'))[key][question]
                        if not isinstance(revision, str):
                            raise ValueError('Invalid question registration')
                    except (OSError, KeyError, ValueError, TypeError):
                        return self.reply(400, '{"error":"问题已更新，请刷新页面"}', 'application/json')
                with closing(sqlite3.connect(DB)) as c:
                    query = "SELECT id,created_at,payload FROM reviews WHERE candidate=? AND cpt_sha256=? AND json_extract(payload,'$.audience')=?"
                    values = [key, current, audience]
                    if kind:
                        query += " AND json_extract(payload,'$.review_kind')=?"
                        values.append(kind)
                        query += " AND json_extract(payload,'$.overall') IN ('确认完全正确','仍有问题')"
                    if question:
                        query += " AND json_extract(payload,'$.question_id')=? AND json_extract(payload,'$.question_revision')=?"
                        values.extend((question, revision))
                    rows = c.execute(query + " ORDER BY id DESC LIMIT 20", values).fetchall()
                return self.reply(200, json.dumps({'cpt_sha256': current, 'audience': audience, 'reviews': [{'id': r[0], 'created_at': r[1], 'human_review': json.loads(r[2])} for r in rows]}, ensure_ascii=False), 'application/json')
            target = (ROOT / (path.lstrip('/') or 'index.html')).resolve()
            if not target.is_relative_to(ROOT) or not target.is_file() or target.name == 'manifest.json':
                return self.reply(404, 'Not found')
            typ = mimetypes.guess_type(str(target))[0] or 'application/octet-stream'
            if target.suffix == '.svg':
                typ = 'image/svg+xml'
            return self.reply(200, target.read_bytes(), typ)

        def do_POST(self):
            path = urlsplit(self.path).path
            try:
                body = self.body()
            except Exception:
                return self.reply(413, 'Request too large')
            if path == '/login':
                data = parse_qs(body.decode())
                ok = hmac.compare_digest(data.get('username', [''])[0], USER) and hmac.compare_digest(data.get('password', [''])[0], PASSWORD)
                if not ok:
                    time.sleep(0.4)
                    return self.reply(403, '账号或密码不正确，请返回重试。')
                raw = str(int(time.time()) + config.session_seconds) + '.' + secrets.token_hex(16)
                token = raw + '.' + sign(raw)
                secure = '; Secure' if self.headers.get('X-Forwarded-Proto') == 'https' else ''
                destination = '/?audience=' + self.audience() + '#role-review' if self.audience() else '/'
                return self.reply(303, '', headers={'Location': destination, 'Set-Cookie': 'm1_review=' + token + '; Path=/; Max-Age=' + str(config.session_seconds) + '; HttpOnly; SameSite=Strict' + secure})
            session = self.session()
            if not session:
                return self.reply(401, '{"error":"请先登录"}', 'application/json')
            if path not in ('/decision', '/clarification', '/stage-review'):
                return self.reply(404, 'Not found')
            scope = ROOT / 'delivery-scope.json'
            if path == '/stage-review':
                if not hmac.compare_digest(self.headers.get('X-CSRF-Token', ''), sign('csrf:' + session)):
                    return self.reply(403, '{"error":"请重新登录"}', 'application/json')
                try:
                    d = json.loads(body)
                    review = d['human_review']
                    current = json.loads(scope.read_text())
                    key = d.get('candidate_key') or 'original-live'
                    if key != 'original-live':
                        identity = registered_review_candidate(ROOT, key, d.get('cpt_sha256'))
                        if not identity:
                            raise ValueError('Unregistered candidate')
                        current = {'current_cpt_sha256': identity[1]}
                    if not d['cpt_sha256'] == current['current_cpt_sha256']:
                        raise ValueError('Invalid review request')
                    if not d.get('displayed_cpt_sha256') == current['current_cpt_sha256']:
                        raise ValueError('Invalid review request')
                    if not review.get('audience') in ('finance', 'it'):
                        raise ValueError('Invalid review request')
                    if not (isinstance(review.get('reviewer'), str) and 0 < len(review['reviewer'].strip()) <= 120):
                        raise ValueError('Invalid review request')
                    whole = review.get('review_kind') == 'whole_report'
                    if review.get('review_kind') not in (None, 'whole_report'):
                        raise ValueError('Invalid review kind')
                    allowed = ('确认完全正确', '仍有问题') if whole else ('待确认', '需修改', '通过已有部分')
                    if not review.get('overall') in allowed:
                        raise ValueError('Invalid review request')
                    if not (isinstance(review.get('notes', ''), str) and len(review.get('notes', '')) <= 12000):
                        raise ValueError('Invalid review request')
                    if whole:
                        registration = json.loads((ROOT/'review-candidates.json').read_text(encoding='utf8')).get(key,{})
                        if (registration.get('whole_report_review') is not True or 'question_id' in review
                                or not registered_review_candidate(ROOT,key,d['cpt_sha256'])):
                            raise ValueError('Whole report review not registered')
                        if review['overall']=='确认完全正确' and review.get('reviewed_entire_cpt') is not True:
                            raise ValueError('Confirm that the entire CPT was reviewed')
                        if review['overall']=='仍有问题' and not review.get('notes','').strip():
                            raise ValueError('Remaining problems require a reason')
                    if 'question_id' in review:
                        question = review['question_id']
                        if not isinstance(question, str) or not question or len(question) > 120:
                            raise ValueError('Invalid question')
                        registered = json.loads((ROOT / 'review-questions.json').read_text(encoding='utf-8'))[key][question]
                        if not isinstance(registered, str) or review.get('question_revision') != registered:
                            raise ValueError('Question changed')
                        if review['overall'] != '待确认' or not review.get('notes', '').strip():
                            raise ValueError('Answer cannot approve a whole report or be empty')
                    answers = review.get('supplemental_answers', {})
                    if not (isinstance(answers, dict) and len(answers) <= 40):
                        raise ValueError('Invalid review request')
                    if not all((isinstance(k, str) and len(k) <= 120 and isinstance(v, str) and (len(v) <= 4000) for (k, v) in answers.items())):
                        raise ValueError('Invalid review request')
                    if not sum((len(v) for v in answers.values())) <= 8000:
                        raise ValueError('Invalid review request')
                    review['supplemental_answers'] = answers
                    review['scope'] = '本轮完整CPT及全部子表；仅代表该角色意见' if whole else '已有数据和计算；缺失项目另行确认'
                except Exception:
                    return self.reply(400, '{"error":"请检查姓名、状态和报表版本"}', 'application/json')
                with closing(sqlite3.connect(DB)) as c:
                    cur = c.execute('INSERT INTO reviews(created_at,candidate,cpt_sha256,payload) VALUES(?,?,?,?)', (time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), key, d['cpt_sha256'], json.dumps(review, ensure_ascii=False)))
                    rid = cur.lastrowid
                    c.commit()
                # Read through a fresh connection before acknowledging a question answer.
                # A visible success must refer to a committed server-side record.
                if 'question_id' in review or whole:
                    with closing(sqlite3.connect(DB)) as c:
                        saved = c.execute('SELECT payload FROM reviews WHERE id=?', (rid,)).fetchone()
                    if not saved or json.loads(saved[0]) != review:
                        return self.reply(500, '{"error":"无法确认保存结果，请保留答复并联系项目组"}', 'application/json')
                kind = 'whole_report_review' if whole else ('question_answer' if 'question_id' in review else 'available_scope_review')
                return self.reply(200, json.dumps({'id': rid, 'submission_kind': kind, 'persisted': True, 'automatic_approval': False}), 'application/json')
            if path == '/clarification':
                if not hmac.compare_digest(self.headers.get('X-CSRF-Token', ''), sign('csrf:' + session)):
                    return self.reply(403, '{"error":"意见令牌无效"}', 'application/json')
                try:
                    d = json.loads(body)
                    review = d['human_review']
                    sha = d['original_source_sha256']
                    expected = json.loads(scope.read_text()).get('original_source_sha256')
                    if not (expected and sha == expected):
                        raise ValueError('Invalid review request')
                    if not review.get('audience') in ('finance', 'it'):
                        raise ValueError('Invalid review request')
                    if not (isinstance(review.get('reviewer'), str) and 0 < len(review['reviewer'].strip()) <= 120):
                        raise ValueError('Invalid review request')
                    if not review.get('overall') in ('待确认', '需修改'):
                        raise ValueError('Invalid review request')
                    if not len(review['answers']) == 6:
                        raise ValueError('Invalid review request')
                    for answer in review['answers']:
                        if not answer['state'] in ('待确认', '需修改', '已确认', '不适用'):
                            raise ValueError('Invalid review request')
                except Exception:
                    return self.reply(400, '{"error":"排查意见或原模板版本不匹配，不能提交验收批准"}', 'application/json')
                with closing(sqlite3.connect(DB)) as c:
                    cur = c.execute('INSERT INTO clarifications(created_at,source_sha256,audience,payload) VALUES(?,?,?,?)', (time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), sha, review['audience'], json.dumps(review, ensure_ascii=False)))
                    rid = cur.lastrowid
                    c.commit()
                return self.reply(200, json.dumps({'id': rid, 'submission_kind': 'clarification', 'automatic_approval': False}), 'application/json')
            if scope.exists() and json.loads(scope.read_text()).get('formal_review_paused'):
                return self.reply(409, '{"error":"原模板迁移尚未完成，正式审核提交已暂停；原有记录保留"}', 'application/json')
            if not hmac.compare_digest(self.headers.get('X-CSRF-Token', ''), sign('csrf:' + session)):
                return self.reply(403, '{"error":"审核令牌无效"}', 'application/json')
            try:
                d = json.loads(body)
                key = d['candidate']
                review = d['human_review']
                if not review.get('audience', 'combined') in ('finance', 'it', 'combined'):
                    raise ValueError('Invalid review request')
                if not MANIFEST.get(key) == d['cpt_sha256']:
                    raise ValueError('Invalid review request')
                if not (isinstance(review, dict) and isinstance(review.get('reviewer'), str) and (0 < len(review['reviewer'].strip()) <= 120)):
                    raise ValueError('Invalid review request')
                if not review.get('overall') in ['待确认', '需修改', '通过当前有限范围']:
                    raise ValueError('Invalid review request')
                if not len(review['answers']) == 6:
                    raise ValueError('Invalid review request')
                for a in review['answers']:
                    if not a['state'] in ['待确认', '需修改', '已确认', '不适用']:
                        raise ValueError('Invalid review request')
            except Exception:
                return self.reply(400, '{"error":"审核信息或版本不匹配"}', 'application/json')
            with closing(sqlite3.connect(DB)) as c:
                cur = c.execute('INSERT INTO reviews(created_at,candidate,cpt_sha256,payload) VALUES(?,?,?,?)', (time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), key, d['cpt_sha256'], json.dumps(review, ensure_ascii=False)))
                rid = cur.lastrowid
                c.commit()
            return self.reply(200, json.dumps({'id': rid, 'automatic_approval': False}), 'application/json')
    return Handler
if __name__ == '__main__':
    ThreadingHTTPServer(('127.0.0.1', 8765), create_handler(ReviewPortalConfig.from_env(os.environ))).serve_forever()
