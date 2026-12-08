import json
import tempfile
import unittest
from pathlib import Path

from bridge import Mock
from gateway import Actor
from mock_demo import ACTOR, identity, setup


class GatewayTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.gateway = setup(Path(tmp.name))

    def submit(self, key, question, actor=ACTOR, token=None):
        return self.gateway.submit(actor, "chat", key, key, question, question, token=token)

    def jobs(self):
        with self.gateway.db() as db:
            return db.execute("SELECT * FROM jobs ORDER BY rowid").fetchall()

    def test_duplicate_followup_and_new_session(self):
        first = self.submit("1", "查看九月")
        self.assertEqual(first, self.submit("1", "查看十月"))
        self.submit("2", "那同比呢")
        self.submit("3", "/new")
        self.submit("4", "看十月")
        while self.gateway.work(Mock()):
            pass
        one, two, _, four = self.jobs()
        self.assertEqual(two["question"], "那同比呢")
        self.assertEqual(json.loads(one["result"])["session_id"], json.loads(two["result"])["session_id"])
        self.assertNotEqual(json.loads(one["result"])["session_id"], json.loads(four["result"])["session_id"])

    def test_suggestion_is_bound_and_consumed_once(self):
        self.submit("1", "查看九月")
        self.gateway.work(Mock())
        with self.gateway.db() as db:
            token = db.execute("SELECT token FROM actions WHERE command LIKE '/save %'").fetchone()[0]
        self.submit("2", "", Actor(ACTOR.tenant, ACTOR.app, "other"), token)
        decision = self.submit("3", "", token=token)
        self.assertEqual(decision, self.submit("4", "", token=token))
        self.assertEqual([row["state"] for row in self.jobs()], ["done", "done", "queued"])
        self.assertTrue(self.jobs()[2]["question"].startswith("/save mock-"))

    def test_admin_revocation_suppresses_old_delivery(self):
        path = self.gateway.directory.path
        config = json.loads(path.read_text())
        config["admins"] = [identity(ACTOR)]
        path.write_text(json.dumps(config))
        self.assertEqual(self.gateway.directory.resolve(ACTOR)["role"], "admin")
        self.submit("1", "查看九月")
        self.gateway.work(Mock())
        config["admins"] = []
        path.write_text(json.dumps(config))
        self.assertEqual(self.gateway.directory.resolve(ACTOR)["role"], "employee")

        class NeverSend:
            def deliver(self, *args):
                raise AssertionError("旧权限下的结果不能发送")

        while self.gateway.send(NeverSend()):
            pass
        with self.gateway.db() as db:
            receipts = db.execute("SELECT DISTINCT receipt FROM outbox").fetchall()
        self.assertEqual([row[0] for row in receipts], ["authorization_changed"])

    def test_retry_only_resends_and_keeps_event_order(self):
        self.submit("1", "查看九月")
        self.gateway.work(Mock())
        sent = []

        class Flaky:
            def deliver(self, chat, key, payload):
                sent.append((key, payload["type"]))
                if len(sent) == 1:
                    raise OSError()
                return key

        now = [1000.0]
        self.gateway.clock = lambda: now[0]
        self.assertTrue(self.gateway.send(Flaky()))
        self.assertFalse(self.gateway.send(Flaky()))
        now[0] += 2
        while self.gateway.send(Flaky()):
            pass
        self.assertEqual(sent[0], sent[1])
        self.assertEqual([kind for _, kind in sent[1:]], ["accepted", "progress", "answer", "suggestion"])
        self.assertFalse(self.gateway.work(Mock()))


    def test_followup_failure_keeps_answer_and_request(self):
        from task_api import Tasks

        class FollowupFailure:
            def ask(self, question, grant, actor, session, progress, emit):
                emit(dict(type="answer", answer="Mock · 已核实答案",
                          request_id="request-one", session_id="session-one"))
                raise OSError("private credentials must never reach the user")

        job = self.submit("one", "查看九月")
        self.gateway.work(FollowupFailure())
        status = Tasks(self.gateway, ACTOR).get(job)
        self.assertEqual(status["phase"], "followup_interrupted")
        self.assertEqual(status["request_id"], "request-one")
        self.assertEqual(status["result"]["answer"], "Mock · 已核实答案")
        self.assertNotIn("private credentials", json.dumps(status))
        self.assertFalse(self.gateway.work(FollowupFailure()))

    def test_exhausted_delivery_blocks_later_messages_only_for_same_job(self):
        now = [1000.0]
        self.gateway.clock = lambda: now[0]
        self.submit("one", "查看九月")
        self.gateway.work(Mock())

        class Failing:
            def deliver(self, *args):
                # A network call must not hold the event store write lock.
                with self.gateway.db() as db:
                    db.execute("UPDATE jobs SET progress=progress")
                raise OSError()

        transport = Failing()
        transport.gateway = self.gateway
        for _ in range(5):
            self.assertTrue(self.gateway.send(transport))
            now[0] += 301
        self.assertFalse(self.gateway.send(transport))
        with self.gateway.db() as db:
            rows = db.execute("SELECT attempts FROM outbox ORDER BY rowid").fetchall()
        self.assertEqual([row[0] for row in rows], [5, 0, 0, 0])


    def test_partial_result_preserves_null_zero_and_completion(self):
        from task_api import Tasks

        class Partial:
            def ask(self, question, grant, actor, session, progress, emit):
                return dict(answer="Mock · A=0，B=NULL，C尚未核验",
                            request_id="partial-one", session_id="partial-session",
                            status="partial", review_pending=True,
                            answer_completion={"reason": "answer_review_paused"})

        job = self.submit("one", "查看九月")
        self.gateway.work(Partial())
        status = Tasks(self.gateway, ACTOR).get(job)
        self.assertEqual(status["result"]["status"], "partial")
        self.assertIn("B=NULL", status["result"]["answer"])
        notice = status["events"][-1]
        self.assertTrue(notice["review_pending"])
        self.assertEqual(notice["answer_completion"]["reason"], "answer_review_paused")

    def test_old_database_migration_is_repeatable(self):
        from gateway import Gateway
        with self.gateway.db() as db:
            db.executescript("""
                DROP TABLE jobs;
                DROP TABLE outbox;
                CREATE TABLE jobs(
                    id TEXT PRIMARY KEY, scope TEXT, generation TEXT, actor TEXT,
                    grant_json TEXT, chat TEXT, event TEXT, message TEXT, raw TEXT,
                    question TEXT, progress INTEGER, state TEXT, result TEXT);
                CREATE TABLE outbox(
                    id TEXT PRIMARY KEY,job TEXT,payload TEXT,receipt TEXT,attempts INTEGER DEFAULT 0);
                INSERT INTO jobs(id,state,result) VALUES('legacy','done','{"answer":"保留旧答案"}');
            """)
        for _ in range(2):
            migrated = Gateway(self.gateway.path, self.gateway.directory)
        with migrated.db() as db:
            row = db.execute("SELECT * FROM jobs WHERE id='legacy'").fetchone()
        self.assertEqual(row["phase"], "finished")
        self.assertEqual(json.loads(row["result"])["answer"], "保留旧答案")


    def test_resume_is_explicit_owned_and_does_not_call_ask(self):
        class Pending:
            def ask(self, *args):
                return dict(answer="Mock · 部分答案", request_id="pending-request",
                            session_id="owned-session", status="incomplete", review_pending=True)

        original = self.submit("one", "查看九月")
        self.gateway.work(Pending())
        foreign = self.submit("two", "/resume " + original, Actor(ACTOR.tenant, ACTOR.app, "other"))
        invalid = self.submit("three", "/resume unknown")
        resume = self.submit("four", "/resume " + original)
        self.assertEqual(resume, self.submit("four", "/resume " + original))

        class ResumeOnly:
            def ask(self, *args):
                raise AssertionError("续审核不能重新问数")

            def resume(self, request, grant, actor, session, progress, emit):
                self.received = (request, session)
                return dict(answer="Mock · 已续审答案", request_id=request, session_id=session,
                            status="success", new_business_queries=0)

        bridge = ResumeOnly()
        self.assertTrue(self.gateway.work(bridge))
        self.assertEqual(bridge.received, ("pending-request", "owned-session"))
        self.assertFalse(self.gateway.work(bridge))
        with self.gateway.db() as db:
            rows = {row["id"]: row for row in db.execute("SELECT * FROM jobs")}
        self.assertEqual(rows[foreign]["state"], "done")
        self.assertEqual(rows[invalid]["state"], "done")
        self.assertEqual(json.loads(rows[resume]["result"])["new_business_queries"], 0)

    def test_history_uses_owned_backend_session(self):
        self.submit("one", "查看九月")
        self.gateway.work(Mock())
        self.submit("two", "/history")

        class HistoryOnly:
            def history(self, grant, session):
                self.session = session
                return [dict(question="Mock · 已归属历史", answer="NULL 与 0")]

        bridge = HistoryOnly()
        self.gateway.work(bridge)
        self.assertTrue(bridge.session)
        with self.gateway.db() as db:
            messages = [json.loads(row[0]) for row in db.execute("SELECT payload FROM outbox")]
        self.assertIn("Mock · 已归属历史\nNULL 与 0", [item.get("text") for item in messages])
