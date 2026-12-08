"""Cookie-authenticated portal API. No anonymous model or database operations."""
import hashlib
import hmac
import json
import secrets
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlsplit


def password_record(password, salt=None):
    salt = salt or secrets.token_hex(20)
    return {'salt':salt, 'hash':hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), 200000).hex()}


def handler(portal):
    config = portal.config
    accounts = config['accounts']
    from .assignments import Assignments
    collaboration=Assignments(portal.store,accounts)
    assets = Path(__file__).parent/'assets'
    failures = {}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *_args):
            pass

        def reply(self, status, body, mime='application/json; charset=utf-8', cookie=None):
            raw = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode('utf8')
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'same-origin')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'")
            if cookie:
                self.send_header('Set-Cookie', cookie)
            self.end_headers()
            self.wfile.write(raw)

        def body(self, max_bytes=65536):
            if self.headers.get('Transfer-Encoding'):
                raise ValueError('不支持分块请求')
            length = int(self.headers.get('Content-Length', 0))
            if not 0 < length <= max_bytes:
                raise ValueError('请求大小不符')
            data = json.loads(self.rfile.read(length).decode('utf8'))
            if not isinstance(data, dict):
                raise ValueError('JSON对象必需')
            return data

        def session(self):
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get('Cookie', ''))
                token = cookie['html_portal'].value
                session = portal.store.session(token)
                if not session or session['username'] not in accounts:
                    return None
                return session | {'account':accounts[session['username']]}
            except (KeyError, ValueError):
                return None

        def origin_ok(self):
            expected = config.get('public_origin') or 'http://'+self.headers.get('Host', '')
            return self.headers.get('Origin') == expected

        def do_GET(self):
            try:
                path = urlsplit(self.path).path
                if path == '/health':
                    self.reply(200, {'ok':True}); return
                if path in {'/','/assets/app.js','/assets/app.css','/assets/collaboration.js','/assets/prototype.css','/assets/ui_flow.js','/assets/ui_flow.css'}:
                    name = {'/':'index.html','/assets/app.js':'app.js','/assets/app.css':'app.css','/assets/collaboration.js':'collaboration.js','/assets/prototype.css':'prototype.css','/assets/ui_flow.js':'ui_flow.js','/assets/ui_flow.css':'ui_flow.css'}[path]
                    mime = {'.html':'text/html; charset=utf-8','.css':'text/css; charset=utf-8','.js':'text/javascript; charset=utf-8'}[Path(name).suffix]
                    self.reply(200, (assets/name).read_bytes(), mime); return
                session = self.session()
                if session is None:
                    self.reply(401, {'error':'请先登录'}); return
                account = session['account']
                if path=='/api/members':
                    self.reply(200,collaboration.members());return
                if path=='/api/my-issues':
                    self.reply(200,collaboration.inbox(session['username']));return
                if path == '/api/session':
                    self.reply(200, {'username':session['username'],'role':account['role'],
                        'reviewer':account['reviewer'],'csrf':session['csrf'],
                        'personal':bool(account.get('personal')),'workflow_mode':config.get('workflow_mode','legacy')}); return
                if path == '/api/profiles':
                    self.reply(200, portal.public_profiles()); return
                if path == '/api/notifications':
                    events=portal.notifications()
                    if config.get('workflow_mode')=='excel_it' and account['role']=='operator':
                        events=[dict(e,message='IT标注已保存' if e['kind']=='feedback_saved' else
                                     'IT提出了需要补充的问题' if e['kind']=='feedback_returned' else e['message']) for e in events]
                    events=[e for e in events+collaboration.notifications(session['username'])
                            if e['created']>float(config.get('notifications_since',0))]
                    events=sorted(events,key=lambda e:e['created'],reverse=True)[:100]
                    self.reply(200, events); return
                if path == '/api/tasks':
                    self.reply(200, portal.list_tasks()); return
                if path.startswith('/api/tasks/'):
                    key = path[len('/api/tasks/'):]
                    self.reply(200, portal.detail(key, account['role'])); return
                if path.startswith('/report/'):
                    parts = path.split('/')
                    if len(parts) != 4:
                        raise KeyError('Not found')
                    data, mime = portal.report_file(parts[2], parts[3] or 'index.html')
                    self.reply(200, data, mime); return
                self.reply(404, {'error':'未找到页面'})
            except (KeyError, FileNotFoundError):
                self.reply(404, {'error':'任务或文件不存在'})
            except (ValueError, TypeError):
                self.reply(400, {'error':'请求或工件校验未通过'})
            except Exception:
                self.reply(500, {'error':'服务暂未完成请求，原任务保留'})

        def do_POST(self):
            try:
                path = urlsplit(self.path).path
                if not self.origin_ok():
                    self.reply(403, {'error':'请求来源不符'}); return
                if path == '/api/login':
                    ip = self.client_address[0]
                    times = [t for t in failures.get(ip, []) if t > time.time()-60]
                    failures[ip] = times
                    if len(times) >= 8:
                        self.reply(429, {'error':'登录尝试过多，请一分钟后重试'}); return
                    body = self.body()
                    username, password = body.get('username',''), body.get('password','')
                    if not isinstance(username,str) or not isinstance(password,str) or len(password)>200:
                        raise ValueError('登录格式不符')
                    account = accounts.get(username)
                    valid = account is not None and hmac.compare_digest(
                        password_record(password, account['salt'])['hash'], account['hash'])
                    if not valid:
                        failures[ip].append(time.time()); self.reply(401, {'error':'账号或密码不正确'}); return
                    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
                    with portal.store.connect() as db:
                        db.execute('DELETE FROM sessions WHERE expires<?', (time.time(),))
                        db.execute('INSERT INTO sessions VALUES(?,?,?,?)', (hashlib.sha256(token.encode()).hexdigest(),username,csrf,time.time()+43200))
                    secure = '; Secure' if config.get('secure_cookies',True) else ''
                    self.reply(200, {'ok':True}, cookie='html_portal='+token+'; HttpOnly; SameSite=Strict; Path=/; Max-Age=43200'+secure); return
                session = self.session()
                if session is None:
                    self.reply(401, {'error':'请先登录'}); return
                if not hmac.compare_digest(self.headers.get('X-CSRF-Token',''),session['csrf']):
                    self.reply(403, {'error':'页面已过期，请刷新后重试'}); return
                account = session['account']
                if path == '/api/logout':
                    cookie = SimpleCookie();cookie.load(self.headers.get('Cookie',''))
                    with portal.store.connect() as db:
                        db.execute('DELETE FROM sessions WHERE token_hash=?',(hashlib.sha256(cookie['html_portal'].value.encode()).hexdigest(),))
                    self.reply(200, {'ok':True},cookie='html_portal=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0');return
                if path == '/api/import-excel':
                    if config.get('workflow_mode')!='excel_it' or account['role'] not in {'admin','operator','it','finance'}:
                        self.reply(403,{'error':'本账号不能上传Excel'});return
                    from .excel_import import import_workbook
                    self.reply(201,import_workbook(self.body(8_100_000),portal.root));return
                body = self.body()
                if path=='/api/issues':
                    self.reply(200,collaboration.act(session['username'],body,portal));return
                if path == '/api/tasks':
                    if account['role'] not in ({'admin','operator','it','finance'} if config.get('workflow_mode')=='excel_it' else {'admin','operator'}):
                        self.reply(403, {'error':'本账号只负责审核'}); return
                    if config.get('workflow_mode')=='excel_it' and not body.get('excel_import'):
                        raise ValueError('请先导入Excel字段')
                    if config.get('workflow_mode')=='excel_it' and (not isinstance(body['excel_import'],dict) or not isinstance(body['excel_import'].get('field_ids'),list)):
                        self.reply(400,{'code':'client_upgrade_required','error':'工作台已升级，请刷新页面后重新选择报表字段。本次未创建任务，原文件和标注仍保留。'});return
                    created=portal.create(body, session['username'])
                    if config.get('workflow_mode')=='excel_it' and created.get('status')=='draft':
                        try:created['preparation']=portal.enqueue(created['id'],'prepare',session['username'])
                        except ValueError:
                            created['preparation']={'state':'not_queued','error':'需求已保存，候选尚未排队。请在任务中点击准备字段候选。'}
                    self.reply(201, created); return
                parts = path.strip('/').split('/')
                if len(parts) == 4 and parts[:2] == ['api','tasks']:
                    task_id, action = parts[2:]
                    if action=='warning-answer':
                        self.reply(200,portal.answer_warning(task_id,body,account,session['username']));return
                    if action=='submit-report':
                        self.reply(200,portal.submit_report(task_id,body,account));return
                    if action == 'plan-guidance':
                        result=portal.save_plan_guidance(task_id,body,account)
                        self.reply(200,{'saved':True,'record_id':result['id'],'sha256':result['sha256']});return
                    if action == 'answer':
                        result = portal.answer(task_id, body, account)
                        self.reply(200, {'saved':True,'record_id':result['id'],'sha256':result['sha256']}); return
                    if action == 'final-review':
                        self.reply(200, portal.final_review(task_id, body, account)); return
                    permitted={'it','finance','operator','admin'} if config.get('workflow_mode')=='excel_it' else {'admin','operator'}
                    if config.get('workflow_mode')=='excel_it' and action=='prepare':permitted|={'admin','operator'}
                    if account['role'] not in permitted:
                        self.reply(403, {'error':'本账号不能启动模型/取数任务'}); return
                    if action=='resolve-conflict':
                        result=portal.resolve_report_conflict(task_id,body,session['username'])
                        self.reply(202 if result.get('queued') else 200,result);return
                    self.reply(202, portal.enqueue(task_id, action, session['username'])); return
                self.reply(404, {'error':'未找到操作'})
            except (KeyError,FileNotFoundError):
                self.reply(404, {'error':'任务、输入或配置不存在'})
            except (ValueError,TypeError,StopIteration):
                self.reply(400, {'error':'操作未通过校验。请确认输入字段、候选版本及当前角色确认状态。'})
            except Exception:
                self.reply(500, {'error':'服务暂未完成请求，原任务保留；请勿反复重放操作'})
    return Handler
