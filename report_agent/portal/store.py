"""Private durable task queue; this SQLite is not an enterprise database."""
import hashlib
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


class Store:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, report_id TEXT NOT NULL,
                  revision INTEGER NOT NULL, data TEXT NOT NULL, status TEXT NOT NULL, created REAL NOT NULL,
                  create_key TEXT UNIQUE NOT NULL, request_hash TEXT NOT NULL, UNIQUE(report_id,revision));
                CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, task_id TEXT NOT NULL,
                  action TEXT NOT NULL, binding TEXT NOT NULL, state TEXT NOT NULL, created REAL NOT NULL,
                  error TEXT, UNIQUE(task_id,action,binding));
                CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY, username TEXT NOT NULL,
                  csrf TEXT NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS final_reviews(id INTEGER PRIMARY KEY,
                  idempotency_key TEXT UNIQUE NOT NULL, task_id TEXT NOT NULL, record TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS notification_events(id INTEGER PRIMARY KEY,
                  task_id TEXT NOT NULL, kind TEXT NOT NULL, created REAL NOT NULL, message TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS report_submissions(id INTEGER PRIMARY KEY,
                  task_id TEXT NOT NULL,candidate_sha256 TEXT NOT NULL,bundle_sha256 TEXT NOT NULL,
                  reviewer TEXT NOT NULL,created REAL NOT NULL,request_key TEXT UNIQUE NOT NULL);
                CREATE TABLE IF NOT EXISTS warning_answers(id INTEGER PRIMARY KEY,
                  task_id TEXT NOT NULL,candidate_sha256 TEXT NOT NULL,bundle_sha256 TEXT NOT NULL,
                  warning_id TEXT NOT NULL,warning_text TEXT NOT NULL,role TEXT NOT NULL,
                  actor TEXT NOT NULL,reviewer TEXT NOT NULL,answer TEXT NOT NULL,
                  created REAL NOT NULL,request_key TEXT UNIQUE NOT NULL);
                CREATE TABLE IF NOT EXISTS report_conflict_decisions(id INTEGER PRIMARY KEY,
                  task_id TEXT NOT NULL,candidate_sha256 TEXT NOT NULL,selection_sha256 TEXT NOT NULL,
                  conflict_id TEXT NOT NULL,option_id TEXT NOT NULL,actor TEXT NOT NULL,
                  created REAL NOT NULL,request_key TEXT UNIQUE NOT NULL,digest TEXT NOT NULL);
            ''')

    def report_conflict_state(self,task,candidate,selection):
        with self.connect() as db:
            rows=db.execute('''SELECT id,conflict_id,option_id FROM report_conflict_decisions
                               WHERE task_id=? AND candidate_sha256=? AND selection_sha256=? ORDER BY id''',
                            (task,candidate,selection)).fetchall()
        return {row['conflict_id']:row['option_id'] for row in rows}, rows[-1]['id'] if rows else 0

    def save_report_conflict_choice(self,task,candidate,selection,conflict,option,actor,key):
        payload=(task,candidate,selection,conflict,option,actor)
        digest=hashlib.sha256(json.dumps(payload,ensure_ascii=False).encode('utf8')).hexdigest()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            previous=db.execute('SELECT digest FROM report_conflict_decisions WHERE request_key=?',(key,)).fetchone()
            if previous:
                if previous['digest']!=digest:
                    raise ValueError('重复的保存标识绑定了不同的处理选择')
                return
            db.execute('''INSERT INTO report_conflict_decisions(task_id,candidate_sha256,selection_sha256,
                          conflict_id,option_id,actor,created,request_key,digest) VALUES(?,?,?,?,?,?,?,?,?)''',
                       (*payload,time.time(),key,digest))
            self.event(db,task,'conflict_decision_saved','已保存报表取数口径')
            db.commit()

    @contextmanager
    def connect(self):
        with sqlite3.connect(self.path, timeout=20) as db:
            db.row_factory = sqlite3.Row
            yield db

    def recover(self):
        with self.connect() as db:
            interrupted=list(db.execute("SELECT task_id FROM jobs WHERE state='running'"))
            db.execute("UPDATE tasks SET status='interrupted' WHERE id IN (SELECT task_id FROM jobs WHERE state='running')")
            db.execute("UPDATE jobs SET state='interrupted',error='Service interrupted; inspect before a new revision' WHERE state='running'")
            for row in interrupted:self.event(db,row['task_id'],'interrupted','服务恢复，任务中断待核对；未自动重跑')

    def get(self, task_id):
        with self.connect() as db:
            row = db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
        if row is None:
            raise KeyError('Task not found')
        return dict(row) | {'data': json.loads(row['data'])}

    def list(self):
        with self.connect() as db:
            return [dict(r) | {'data': json.loads(r['data'])} for r in db.execute('SELECT * FROM tasks ORDER BY created DESC LIMIT 200')]

    def jobs(self, task_id):
        with self.connect() as db:
            return [dict(r) for r in db.execute('SELECT id,action,state,created,error FROM jobs WHERE task_id=? ORDER BY created', (task_id,))]

    def enqueue(self, task_id, action, binding, limit):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT id,state FROM jobs WHERE task_id=? AND action=? AND binding=?', (task_id, action, binding)).fetchone()
            if old:
                return {'job_id': old['id'], 'state': old['state'], 'new_job': False}
            if db.execute("SELECT COUNT(*) FROM jobs WHERE state IN ('queued','running')").fetchone()[0] >= limit:
                raise ValueError('队列已满，请稍后再提交')
            key = uuid.uuid4().hex
            db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,NULL)', (key, task_id, action, binding, 'queued', time.time()))
            db.execute("UPDATE tasks SET status='queued' WHERE id=?", (task_id,))
            self.event(db,task_id,'queued',{'prepare':'候选准备已排队','alternatives':'待核对字段已排队重搜'}.get(action,'报表生成已排队'))
            return {'job_id': key, 'state': 'queued', 'new_job': True}

    def claim(self):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY created LIMIT 1").fetchone()
            if not row:
                return None
            db.execute("UPDATE jobs SET state='running' WHERE id=?", (row['id'],))
            db.execute("UPDATE tasks SET status='running' WHERE id=?", (row['task_id'],))
            self.event(db,row['task_id'],'running',{'prepare':'开始准备候选','alternatives':'正在查找下一组字段候选'}.get(row['action'],'开始生成报表'))
            return dict(row)

    def finish(self, job, state, error=None, *, outcome=None):
        with self.connect() as db:
            retrieval=(outcome or {}).get('retrieval_status')
            incomplete=state=='html_ready' and retrieval in {'not_retrieved','partial_columns_available','partial_columns_empty'}
            db.execute('UPDATE jobs SET state=?,error=? WHERE id=?',
                       ('failed' if error else 'data_pending' if incomplete else 'succeeded', error, job['id']))
            db.execute('UPDATE tasks SET status=? WHERE id=?', (state, job['task_id']))
            titles={'html_ready':'HTML报表生成成功','awaiting_confirmation':'候选方案已准备，等待确认',
                    'candidate_returned':'候选已打回，未继续生成','failed':'任务未完成，请查看任务详情',
                    'awaiting_mapping':'仍需补充业务口径，未继续取数','planning_rejected':'查询方案未通过校验',
                    'unknown_generation':'模型结果待核对，未自动重跑','unknown_execution':'取数结果待核对，未自动重跑',
                    'scoped_confirmation_ready':'方案已确认，等待启动生成','candidate_needs_evidence':'候选需要补充说明',
                    'candidate_conflict':'双方选择不一致，需核对后继续'}
            kind='html_ready' if state=='html_ready' else 'job_failed' if error else 'job_finished'
            message=titles.get(state,'任务状态已更新：'+state)
            if state=='html_ready' and outcome:
                if retrieval=='not_retrieved':kind='retrieval_pending';message='报表方案已保存，取数待恢复'
                elif retrieval in {'partial_columns_available','partial_columns_empty'}:
                    kind='retrieval_pending';message='已执行可核验字段的样本查询，仍有列待取数'
                elif retrieval=='query_executed_empty':kind='query_empty';message='只读查询已执行，当前条件返回0条记录'
                elif retrieval=='rows_available':message='报表已生成，已取得'+str(outcome.get('row_count',0))+'行数据'
            self.event(db,job['task_id'],kind,message)

    @staticmethod
    def event(db,task_id,kind,message):
        db.execute('INSERT INTO notification_events(task_id,kind,created,message) VALUES(?,?,?,?)',
                   (task_id,kind,time.time(),message))

    def events(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute('SELECT * FROM notification_events ORDER BY id DESC LIMIT 200')]

    def session(self, token):
        with self.connect() as db:
            row = db.execute('SELECT * FROM sessions WHERE token_hash=? AND expires>?', (hashlib.sha256(token.encode()).hexdigest(), time.time())).fetchone()
        return dict(row) if row else None
