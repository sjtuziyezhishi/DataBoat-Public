"""Private-chat gateway. Only authenticated transports call submit or confirm."""
import hashlib
import json
import sqlite3
import time
from attachments import Attachments
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from authorization import Directory

COMMANDS = {
    "skill": ("/save", "/skip"),
    "semantic": ("/confirm-meaning", "/reject-meaning"),
}


@dataclass(frozen=True)
class Actor:
    tenant: str
    app: str
    open_id: str


class DemoDirectory:
    """Synthetic authorization for a separately configured Mock-only receiver."""

    def __init__(self, tenant, app):
        if not tenant or not app:
            raise ValueError("Demo需要可信租户和应用范围")
        self.tenant = tenant
        self.app = app

    def resolve(self, actor):
        if actor.tenant != self.tenant or actor.app != self.app or not actor.open_id:
            raise PermissionError("身份不属于Demo应用范围")
        identity = json.dumps((actor.tenant, actor.app, actor.open_id))
        return {
            "subject": "demo:" + hashlib.sha256(identity.encode()).hexdigest(),
            "company": "MOCK_ORG", "department": "MOCK_DEPARTMENT", "role": "demo",
            "organization_id": "MOCK_ORG", "department_id": "MOCK_DEPARTMENT",
            "pilot_department": None,
        }


class Gateway:
    """One backend worker per database. Outbound delivery has its own loop."""

    def __init__(self, path, directory, clock=time.time):
        self.clock = clock
        self.path = path
        self.directory = directory
        with self.db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS conversations(
                scope TEXT PRIMARY KEY, generation TEXT NOT NULL, progress INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions(
                generation TEXT PRIMARY KEY, backend_id TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS jobs(
                id TEXT PRIMARY KEY, scope TEXT NOT NULL, generation TEXT NOT NULL,
                actor TEXT NOT NULL, grant_json TEXT, chat TEXT NOT NULL,
                event TEXT NOT NULL, message TEXT NOT NULL, raw TEXT NOT NULL,
                question TEXT NOT NULL, progress INTEGER NOT NULL,
                state TEXT NOT NULL, result TEXT,
                UNIQUE(actor,event), UNIQUE(actor,message));
            CREATE TABLE IF NOT EXISTS outbox(
                id TEXT PRIMARY KEY, job TEXT NOT NULL, payload TEXT NOT NULL,
                receipt TEXT, attempts INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS progress_cards(
                job TEXT PRIMARY KEY, message_id TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS outbox_parts(
                outbox_id TEXT NOT NULL, part_index INTEGER NOT NULL, receipt TEXT NOT NULL,
                PRIMARY KEY(outbox_id,part_index));
            CREATE TABLE IF NOT EXISTS outbox_plans(
                outbox_id TEXT PRIMARY KEY, plan_json TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS backend_events(
                job TEXT NOT NULL, event_json TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS actions(
                token TEXT PRIMARY KEY, job TEXT NOT NULL, command TEXT NOT NULL,
                proposal TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0);
            """)
            # Extend databases created by the first gateway version in place.
            for table, columns in {
                "jobs": {
                    "phase": "TEXT NOT NULL DEFAULT 'queued'",
                    "resume_request_id": "TEXT",
                    "error_type": "TEXT",
                    "request_id": "TEXT",
                    "backend_session_id": "TEXT",
                },
                "actions": {
                    "category": "TEXT NOT NULL DEFAULT ''",
                    "origin_request_id": "TEXT",
                    "decision_job": "TEXT",
                },
                "outbox": {
                    "next_attempt_at": "REAL NOT NULL DEFAULT 0",
                    "plan_version": "INTEGER NOT NULL DEFAULT 1",
                    "error_type": "TEXT",
                    "error_operation": "TEXT",
                    "api_error_code": "INTEGER",
                    "message_kind": "TEXT NOT NULL DEFAULT ''",
                    "warning_outbox_id": "TEXT",
                },
            }.items():
                existing = {column["name"] for column in db.execute(f"PRAGMA table_info({table})")}
                for name, definition in columns.items():
                    if name not in existing:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
            db.execute("UPDATE actions SET category='semantic' WHERE category='' AND command LIKE '/%meaning %'")
            db.execute("UPDATE actions SET category='skill' WHERE category=''")
            db.execute("UPDATE jobs SET phase='finished' WHERE state='done' AND phase='queued'")
        self.files = Attachments(self)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def emit(self, db, job, kind, **data):
        identity = uuid.uuid4().hex
        db.execute("INSERT INTO outbox(id,job,payload,plan_version,message_kind) VALUES(?,?,?,3,?)",
                   (identity, job, json.dumps(dict(type=kind, **data), ensure_ascii=False), kind))
        return identity

    def message_plan(self, outbox_id, payload):
        from presentation import plan_messages
        with self.db() as db:
            saved = db.execute("SELECT plan_json FROM outbox_plans WHERE outbox_id=?", (outbox_id,)).fetchone()
            if saved:
                return json.loads(saved["plan_json"])
            plan = plan_messages(payload)
            db.execute("INSERT OR IGNORE INTO outbox_plans VALUES(?,?)", (outbox_id, json.dumps(plan, ensure_ascii=False)))
            return json.loads(db.execute("SELECT plan_json FROM outbox_plans WHERE outbox_id=?", (outbox_id,)).fetchone()[0])

    def submit(self, actor, chat, event, message, raw, question, thread="", token=None):
        identity = json.dumps(vars(actor))
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT id FROM jobs WHERE actor=? AND (event=? OR message=?)",
                               (identity, event, message)).fetchone()
            if prior:
                return prior["id"]
            job = uuid.uuid4().hex
            try:
                grant = json.dumps(self.directory.resolve(actor), sort_keys=True)
            except PermissionError:
                grant = None
            scope = json.dumps((identity, chat, thread, grant))
            db.execute("INSERT OR IGNORE INTO conversations VALUES(?,?,1)", (scope, uuid.uuid4().hex))
            if grant and token is None and question == "/new":
                db.execute("UPDATE conversations SET generation=? WHERE scope=?",
                           (uuid.uuid4().hex, scope))
            if grant and token is None and question in ("/progress on", "/progress off"):
                db.execute("UPDATE conversations SET progress=? WHERE scope=?",
                           (int(question.endswith("on")), scope))
            session = db.execute("SELECT * FROM conversations WHERE scope=?", (scope,)).fetchone()
            local = None
            if grant is None:
                local = "请联系负责人核对公司、部门与应用可见范围。"
            elif token is not None:
                action = db.execute("""SELECT a.* FROM actions a JOIN jobs j ON j.id=a.job
                                       WHERE a.token=? AND j.scope=? AND j.generation=?""",
                                    (token, scope, session["generation"])).fetchone()
                if action and action["decision_job"]:
                    return action["decision_job"]
                if action and not action["used"]:
                    question = action["command"]
                    db.execute("""UPDATE actions SET used=1,decision_job=? WHERE proposal=? AND category=?
                                  AND job IN (SELECT id FROM jobs WHERE scope=? AND generation=?)""",
                               (job, action["proposal"], action["category"], scope, session["generation"]))
                else:
                    local = "此建议已处理或已失效。"
            elif question == "/new":
                local = "已创建新会话。"
            elif question in ("/progress on", "/progress off"):
                local = "进度提示已开启。" if session["progress"] else "进度提示已关闭。"
            elif question == "/help":
                local = "直接发送问题或追问。/new 新会话，/history 查看本会话，/pending 查看待确认建议，/progress on 或 off 设置进度。"
                if json.loads(grant).get("role") == "demo":
                    local = "Demo模式：回复为固定模拟样例，可测试提问、追问、卡片和文件。\n" + local
                    local += "\n展示验收：/demo table、/demo long、/demo partial、/demo incomplete、/demo preview、/demo denied、/demo error、/demo followup-error。均不调用模型或数据库。"
            elif question.strip() and question.split(maxsplit=1)[0] in {c for pair in COMMANDS.values() for c in pair}:
                local = "请使用当前会话中的建议卡片。"
            resume_request = None
            if grant and token is None and question.startswith("/resume "):
                source_id = question.removeprefix("/resume ").strip()
                source = db.execute("""SELECT * FROM jobs WHERE id=? AND scope=? AND generation=?""",
                                    (source_id, scope, session["generation"])).fetchone()
                original = json.loads(source["result"]) if source and source["result"] else {}
                if (source and self.authorized(source) and original.get("review_pending")
                        and source["request_id"]):
                    resume_request = source["request_id"]
                else:
                    local = "该任务不属于当前会话，或没有可继续的审核。"
            db.execute("""INSERT INTO jobs(
                id,scope,generation,actor,grant_json,chat,event,message,raw,question,progress,state,result)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,NULL)""",
                       (job, scope, session["generation"], identity, grant, chat, event, message,
                        raw, question, session["progress"], "done" if local else "queued"))
            if resume_request:
                db.execute("UPDATE jobs SET resume_request_id=? WHERE id=?", (resume_request, job))
            if local:
                db.execute("UPDATE jobs SET phase='finished' WHERE id=?", (job,))
            self.emit(db, job, "local" if local else "accepted", text=local or "已收到，正在排队。")
            return job

    def suggestion(self, db, job, category, item, data):
        proposal = item.get("proposal_id") or item.get("id")
        if not isinstance(proposal, str) or not proposal or any(c.isspace() for c in proposal):
            return False
        prior = db.execute("""SELECT a.* FROM actions a JOIN jobs j ON j.id=a.job
                              WHERE j.scope=? AND j.generation=? AND a.category=? AND a.proposal=?""",
                           (job["scope"], job["generation"], category, proposal)).fetchall()
        if any(action["used"] for action in prior):
            decision = next((action["decision_job"] for action in prior if action["decision_job"]), None)
            self.emit(db, job["id"], "notice",
                      text="该建议已提交处理，请查看确认任务回执。" + ("任务编号 " + decision if decision else ""))
            return False
        origin = item.get("origin_request_id") or data.get("origin_request_id") or data.get("request_id")
        commands = [command + " " + proposal for command in COMMANDS[category]]
        existing = {action["command"]: action["token"] for action in prior}
        tokens = [existing.get(command) or uuid.uuid4().hex for command in commands]
        for token, command in zip(tokens, commands):
            if command not in existing:
                db.execute("""INSERT INTO actions(token,job,command,proposal,used,category,origin_request_id)
                              VALUES(?,?,?,?,0,?,?)""", (token, job["id"], command, proposal, category, origin))
        title = item.get("title") or item.get("name")
        detail = item.get("content") if category == "semantic" else item.get("description")
        text = item.get("prompt") or ("\n".join(part for part in (title, detail) if part)) or data.get("message") or "待确认建议"
        self.emit(db, job["id"], "suggestion", tokens=tokens, text=text, category=category,
                  proposal_id=proposal, request_id=origin, recovered=bool(data.get("recovered")))
        return True

    def authorized(self, job):
        try:
            grant = self.directory.resolve(Actor(**json.loads(job["actor"])))
        except PermissionError:
            return job["grant_json"] is None
        return json.dumps(grant, sort_keys=True) == job["grant_json"]

    def recover(self):
        with self.db() as db:
            for job in db.execute("SELECT id,phase,result,grant_json FROM jobs WHERE state='running'").fetchall():
                result = json.loads(job["result"]) if job["result"] else {}
                answered = job["phase"] == "followup" or bool(result.get("answer"))
                phase = "followup_interrupted" if answered else "interrupted"
                from result_status import describe_failure
                display = describe_failure(RuntimeError(), answered, job["id"])
                if job["grant_json"] and json.loads(job["grant_json"]).get("role") == "demo":
                    display["text"] = "Mock · 展示状态\n" + display["text"]
                self.emit(db, job["id"], "result_status", **display)
                db.execute("UPDATE jobs SET state='interrupted',phase=? WHERE id=?", (phase, job["id"]))

    def work(self, bridge):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            job = db.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY rowid LIMIT 1").fetchone()
            if job is None:
                return False
            db.execute("UPDATE jobs SET state='running',phase='running' WHERE id=?", (job["id"],))
            session = db.execute("SELECT backend_id FROM sessions WHERE generation=?",
                                 (job["generation"],)).fetchone()

        delivered = set()
        answer_result = {}

        def event(data):
            kind = data["type"]
            with self.db() as db:
                db.execute("INSERT INTO backend_events VALUES(?,?)",
                           (job["id"], json.dumps(data, ensure_ascii=False)))
                db.execute("""UPDATE jobs SET request_id=COALESCE(?,request_id),
                              backend_session_id=COALESCE(?,backend_session_id) WHERE id=?""",
                           (data.get("request_id"), data.get("session_id"), job["id"]))
                if kind == "restored_answer":
                    self.emit(db, job["id"], "restored_answer", text=data["answer"],
                              request_id=data.get("request_id"), origin_request_id=data.get("origin_request_id"))
                elif kind == "answer":
                    answer_result.update({key: data[key] for key in
                                          ("answer", "request_id", "session_id") if key in data})
                    db.execute("UPDATE jobs SET phase='followup',result=? WHERE id=?",
                               (json.dumps(answer_result, ensure_ascii=False), job["id"]))
                    self.emit(db, job["id"], "answer", text=data["answer"],
                              request_id=data.get("origin_request_id") or data.get("request_id"))
                    delivered.add(data["answer"])
                elif kind == "progress" and job["progress"]:
                    self.emit(db, job["id"], "progress", text=data["message"])
                elif kind == "notice":
                    self.emit(db, job["id"], "notice", text=data["message"])
                elif kind == "analysis_step" and job["progress"]:
                    self.emit(db, job["id"], "progress", text="分析轮次 {}".format(data["number"]))
                elif kind in ("skill_suggestion", "semantic_suggestion"):
                    category = kind.split("_")[0]
                    items = [data.get("proposal")] if category == "skill" else data.get("items", [])
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        self.suggestion(db, job, category, item, data)
                elif kind == "semantic_updates" and job["progress"]:
                    saved = [item for item in data.get("items", []) if item.get("status") in ("verified", "observed")]
                    if saved:
                        self.emit(db, job["id"], "notice",
                                  text="已记录" + str(len(saved)) + "条有证据的知识，后续可检索。",
                                  update_count=len(saved))
                if data.get("session_id"):
                    db.execute("INSERT OR REPLACE INTO sessions VALUES(?,?)",
                               (job["generation"], data["session_id"]))
            if kind == "table_export":
                try:
                    files = self.files.export_table(job["id"], data)
                    with self.db() as db:
                        for file in files:
                            queued = db.execute("SELECT 1 FROM attachment_deliveries WHERE file_id=?",
                                                (file["file_id"],)).fetchone()
                            if not queued:
                                outbox = self.emit(db, job["id"], "file", text=file["name"], **file)
                                db.execute("INSERT INTO attachment_deliveries VALUES(?,?)",
                                           (file["file_id"], outbox))
                except Exception as error:
                    with self.db() as db:
                        self.emit(db, job["id"], "notice", text="完整附件暂未就绪，已返回的答案仍可查看。")
                        db.execute("UPDATE jobs SET error_type=? WHERE id=?", (type(error).__name__, job["id"]))
            elif kind == "answer":
                from presentation import needs_source_file
                if needs_source_file(data["answer"]):
                    try:
                        file = self.files.export_text(job["id"], data["answer"])
                        with self.db() as db:
                            if not db.execute("SELECT 1 FROM attachment_deliveries WHERE file_id=?", (file["file_id"],)).fetchone():
                                queued = self.emit(db, job["id"], "file", text=file["name"], **file)
                                db.execute("INSERT INTO attachment_deliveries VALUES(?,?)", (file["file_id"], queued))
                    except Exception as error:
                        with self.db() as db:
                            self.emit(db, job["id"], "notice", text="原始回答正文附件暂未就绪，完整消息分段仍可查看。")
                            db.execute("UPDATE jobs SET error_type=? WHERE id=?", (type(error).__name__, job["id"]))

        try:
            if not self.authorized(job):
                raise PermissionError()
            if job["question"] == "/pending":
                if hasattr(bridge, "pending"):
                    pending = bridge.pending(json.loads(job["grant_json"]),
                                             session["backend_id"] if session else None)
                    count = 0
                    with self.db() as db:
                        available = {(category, item.get("proposal_id") or item.get("id"))
                                     for category, items in (("skill", pending["skills"]), ("semantic", pending["semantics"]))
                                     for item in items}
                        existing = db.execute("""SELECT a.* FROM actions a JOIN jobs j ON j.id=a.job
                                                 WHERE j.scope=? AND j.generation=? AND a.used=0""",
                                              (job["scope"], job["generation"])).fetchall()
                        for action in existing:
                            if (action["category"], action["proposal"]) not in available:
                                db.execute("UPDATE actions SET used=1 WHERE token=?", (action["token"],))
                        for category, items in (("skill", pending["skills"]), ("semantic", pending["semantics"])):
                            for item in items:
                                if self.suggestion(db, job, category, item, {"recovered": True}):
                                    count += 1
                        self.emit(db, job["id"], "notice", text="可操作的待确认建议共" + str(count) + "条。")
                else:
                    with self.db() as db:
                        originals = db.execute("""SELECT DISTINCT o.payload FROM outbox o JOIN jobs j ON j.id=o.job
                                                  WHERE j.scope=? AND j.generation=? ORDER BY o.rowid""",
                                               (job["scope"], job["generation"])).fetchall()
                        shown = set()
                        for row in originals:
                            payload = json.loads(row["payload"])
                            if payload.get("type") != "suggestion":
                                continue
                            tokens = tuple(payload["tokens"])
                            if tokens in shown:
                                continue
                            active = db.execute("SELECT 1 FROM actions WHERE token=? AND used=0", (tokens[0],)).fetchone()
                            if active:
                                self.emit(db, job["id"], "suggestion",
                                          **{k: v for k, v in payload.items() if k not in ("type", "recovered")},
                                          recovered=True)
                                shown.add(tokens)
                        self.emit(db, job["id"], "notice", text="可操作的待确认建议共" + str(len(shown)) + "条。")
                result = None
            elif job["question"] == "/history":
                if hasattr(bridge, "history"):
                    turns = bridge.history(json.loads(job["grant_json"]),
                                           session["backend_id"] if session else None)
                else:
                    with self.db() as db:
                        rows = db.execute("""SELECT question,result FROM jobs WHERE generation=?
                                             AND state='done' AND result IS NOT NULL ORDER BY rowid DESC LIMIT 8""",
                                          (job["generation"],)).fetchall()
                    turns = [dict(question=row["question"], **json.loads(row["result"]))
                             for row in reversed(rows)]
                event({"type": "answer", "answer": "\n\n".join(
                    turn["question"] + "\n" + (turn.get("answer") or "") for turn in turns) or "本会话暂无历史。"})
                result = None
            elif job["resume_request_id"]:
                result = bridge.resume(job["resume_request_id"], json.loads(job["grant_json"]), job["actor"],
                                       session["backend_id"] if session else None, bool(job["progress"]), event)
                if result.get("answer") and result["answer"] not in delivered:
                    event(dict(result, type="answer"))
            else:
                result = bridge.ask(job["question"], json.loads(job["grant_json"]), job["actor"],
                                    session["backend_id"] if session else None, bool(job["progress"]), event)
                if result.get("answer") and result["answer"] not in delivered:
                    event(dict(result, type="answer"))
                if result.get("session_id"):
                    event({"type": "session", "session_id": result["session_id"],
                           "request_id": result.get("request_id")})
            with self.db() as db:
                if result:
                    from result_status import describe_result
                    display = describe_result(result, job["id"])
                    if display:
                        if json.loads(job["grant_json"]).get("role") == "demo":
                            display["text"] = "Mock · 展示状态\n" + display["text"]
                        self.emit(db, job["id"], "result_status", **display)
                db.execute("UPDATE jobs SET state='done',phase='finished',result=? WHERE id=?",
                           (json.dumps(result, ensure_ascii=False) if result is not None else None, job["id"]))
        except Exception as error:
            with self.db() as db:
                phase = "followup_interrupted" if delivered else "interrupted"
                db.execute("UPDATE jobs SET state='interrupted',phase=?,error_type=? WHERE id=?",
                           (phase, type(error).__name__, job["id"]))
                from result_status import describe_failure
                display = describe_failure(error, bool(delivered), job["id"])
                if job["grant_json"] and json.loads(job["grant_json"]).get("role") == "demo":
                    display["text"] = "Mock · 展示状态\n" + display["text"]
                self.emit(db, job["id"], "result_status", **display)
        return True

    def send(self, transport, outbox_id=None):
        # One sender owns this database. Release SQLite before network I/O so
        # a slow API cannot block backend event persistence.
        with self.db() as db:
            row = db.execute("""SELECT o.*,j.actor,j.grant_json,j.chat FROM outbox o JOIN jobs j ON j.id=o.job
                                WHERE o.receipt IS NULL AND o.attempts<5 AND o.next_attempt_at<=?
                                AND NOT EXISTS (SELECT 1 FROM outbox earlier WHERE earlier.job=o.job
                                    AND earlier.rowid<o.rowid AND earlier.receipt IS NULL
                                    AND (o.message_kind<>'result_status' OR earlier.message_kind<>'file'))
                                AND (? IS NULL OR o.id=?)
                                ORDER BY CASE WHEN o.message_kind='result_status' THEN 0 ELSE 1 END,
                                    o.rowid LIMIT 1""", (self.clock(), outbox_id, outbox_id)).fetchone()
        if row is None:
            return False
        def load_receipt(index):
            if not self.authorized(row):
                raise PermissionError("当前授权已变更")
            with self.db() as db:
                part = db.execute("SELECT receipt FROM outbox_parts WHERE outbox_id=? AND part_index=?",
                                  (row["id"], index)).fetchone()
            return part["receipt"] if part else None

        def save_receipt(index, receipt, progress=False):
            with self.db() as db:
                db.execute("INSERT OR REPLACE INTO outbox_parts VALUES(?,?,?)", (row["id"], index, receipt))
                if progress:
                    db.execute("INSERT OR REPLACE INTO progress_cards VALUES(?,?)", (row["job"], receipt))

        try:
            if not self.authorized(row):
                receipt = "authorization_changed"
            elif hasattr(transport, "deliver_parts"):
                payload = json.loads(row["payload"])
                payload["_plan_version"] = row["plan_version"]
                payload["_job_id"] = row["job"]
                receipt = transport.deliver_parts(row["chat"], row["id"], payload, load_receipt, save_receipt)
            else:
                receipt = transport.deliver(row["chat"], row["id"], json.loads(row["payload"]))
            with self.db() as db:
                db.execute("""UPDATE outbox SET receipt=?,error_type=NULL,
                              error_operation=NULL,api_error_code=NULL WHERE id=?""", (receipt, row["id"]))
        except Exception as error:
            from delivery_errors import diagnostics
            operation, code = diagnostics(error)
            attempts = row["attempts"] + 1
            delay = min(300, 2 ** attempts)
            with self.db() as db:
                db.execute("""UPDATE outbox SET attempts=?,next_attempt_at=?,error_type=?,
                              error_operation=?,api_error_code=? WHERE id=?""",
                           (attempts, self.clock() + delay, type(error).__name__, operation, code, row["id"]))
                if attempts >= 5 and row["message_kind"] == "file" and not row["warning_outbox_id"]:
                    text = "附件本次发送失败，已返回的答案保留。请联系负责人按原任务重试发送。\n任务编号 " + row["job"]
                    if row["grant_json"] and json.loads(row["grant_json"]).get("role") == "demo":
                        text = "Mock · 展示状态\n" + text
                    warning = self.emit(db, row["job"], "result_status", title="附件发送未完成",
                                        text=text, outcome="delivery_error")
                    db.execute("UPDATE outbox SET warning_outbox_id=? WHERE id=?", (warning, row["id"]))
        return True
