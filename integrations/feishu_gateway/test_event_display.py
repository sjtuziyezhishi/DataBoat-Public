import json
import tempfile
import unittest
from pathlib import Path

from bridge import Mock
from gateway import Gateway
from mock_demo import ACTOR, setup
from pending_views import pending_view
from presentation import plan_messages
from task_api import Tasks


class EventDisplayTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.gateway = setup(Path(temporary.name))
        self.tasks = Tasks(self.gateway, ACTOR)

    def test_restored_answer_keeps_origin_and_is_not_a_new_delivered_answer(self):
        class Interrupted:
            def ask(self, question, grant, actor, session, progress, emit):
                emit(dict(type="restored_answer", answer="历史正文",
                          request_id="current", origin_request_id="previous", session_id="session"))
                raise OSError()

        job = self.tasks.submit("继续看", "one")
        self.gateway.work(Interrupted())
        response = self.tasks.get(job)
        restored = next(event for event in response["events"] if event["type"] == "restored_answer")
        self.assertEqual(restored["origin_request_id"], "previous")
        self.assertFalse(any(event["type"] == "answer" for event in response["events"]))
        self.assertEqual(response["phase"], "interrupted")
        self.assertEqual(response["result"], {})
        short = plan_messages(restored)[0][1]
        self.assertEqual(short["header"]["title"]["content"], "恢复的历史答案")
        self.assertEqual(short["elements"][0]["content"], "历史正文")
        self.assertIn("previous", short["elements"][1]["elements"][0]["content"])
        long = plan_messages(dict(restored, text="历史正文" * 4000))
        self.assertIn("previous", long[0][1]["text"])
        self.assertEqual("".join(part["text"] for _, part in long[1:]), "历史正文" * 4000)

    def test_semantic_updates_only_report_actual_verified_observations_when_progress_enabled(self):
        class Updates:
            def ask(self, question, grant, actor, session, progress, emit):
                emit(dict(type="semantic_updates", items=[
                    {"status": "verified"}, {"status": "observed"}, {"status": "pending_confirmation"}]))
                return dict(answer="Mock · 答案", status="chat", session_id=session or "session")

        first = self.tasks.submit("看数据", "one")
        self.gateway.work(Updates())
        response = self.tasks.get(first)
        notices = [event for event in response["events"] if event.get("update_count")]
        self.assertEqual(notices[0]["update_count"], 2)
        self.assertNotIn("已保存", notices[0]["text"])
        self.tasks.submit("/progress off", "two")
        second = self.tasks.submit("继续", "three")
        self.gateway.work(Updates())
        self.assertFalse(any(event.get("update_count") for event in self.tasks.get(second)["events"]))

    def test_local_pending_recovery_reuses_tokens_after_restart_and_new_session_invalidates_them(self):
        first = self.tasks.submit("看数据", "one")
        self.gateway.work(Mock())
        first_suggestion = next(e for e in self.tasks.get(first)["events"] if e["type"] == "suggestion")
        reopened = Gateway(self.gateway.path, self.gateway.directory)
        tasks = Tasks(reopened, ACTOR)
        pending = tasks.submit("/pending", "two")
        reopened.work(Mock())
        restored = next(e for e in tasks.get(pending)["events"] if e["type"] == "suggestion")
        self.assertTrue(restored["recovered"])
        self.assertEqual(restored["tokens"], first_suggestion["tokens"])
        self.assertEqual(restored["request_id"], first_suggestion["request_id"])
        decision = tasks.submit("", "three", token=restored["tokens"][0])
        self.assertEqual(decision, tasks.submit("", "four", token=first_suggestion["tokens"][1]))
        reopened.work(Mock())
        tasks.submit("/new", "five")
        invalid = tasks.submit("", "six", token=restored["tokens"][0])
        self.assertEqual(tasks.get(invalid)["state"], "done")
        self.assertIn("失效", tasks.get(invalid)["events"][0]["text"])

    def test_authoritative_pending_recovers_multiple_categories_and_invalidates_missing_cards(self):
        first = self.tasks.submit("看数据", "one")
        self.gateway.work(Mock())
        stale = next(e for e in self.tasks.get(first)["events"] if e["type"] == "suggestion")

        class Pending:
            def pending(self, grant, session):
                self.session = session
                return {
                    "skills": [{"proposal_id": "same-id", "name": "技能名称", "description": "技能描述",
                                "origin_request_id": "skill-origin"}],
                    "semantics": [{"id": "same-id", "title": "业务定义", "content": "定义正文",
                                   "origin_request_id": "semantic-origin"}],
                }

        pending_bridge = Pending()
        job = self.tasks.submit("/pending", "two")
        self.gateway.work(pending_bridge)
        suggestions = [e for e in self.tasks.get(job)["events"] if e["type"] == "suggestion"]
        self.assertEqual(len(suggestions), 2)
        self.assertTrue(pending_bridge.session)
        self.assertEqual({e["request_id"] for e in suggestions}, {"skill-origin", "semantic-origin"})
        skill = next(e for e in suggestions if e["category"] == "skill")
        semantic = next(e for e in suggestions if e["category"] == "semantic")
        self.assertEqual(skill["text"], "技能名称\n技能描述")
        self.assertEqual(semantic["text"], "业务定义\n定义正文")
        invalid = self.tasks.submit("", "three", token=stale["tokens"][0])
        self.assertEqual(self.tasks.get(invalid)["state"], "done")
        skill_job = self.tasks.submit("", "four", token=skill["tokens"][0])
        semantic_job = self.tasks.submit("", "five", token=semantic["tokens"][0])
        with self.gateway.db() as db:
            commands = [db.execute("SELECT question FROM jobs WHERE id=?", (identity,)).fetchone()[0]
                        for identity in (skill_job, semantic_job)]
        self.assertEqual(commands, ["/save same-id", "/confirm-meaning same-id"])

        class Confirm:
            def ask(self, question, grant, actor, session, progress, emit):
                field = "skill_confirmation" if question.startswith("/save") else "semantic_confirmation"
                return dict(answer="Mock · 后端已返回确认回执", status="success", session_id=session,
                            **{field: {"proposal_id": "same-id", "status": "approve"}})

        self.assertEqual(self.tasks.get(skill_job)["result"], {})
        self.gateway.work(Confirm())
        self.gateway.work(Confirm())
        self.assertEqual(self.tasks.get(skill_job)["result"]["skill_confirmation"]["status"], "approve")
        self.assertEqual(self.tasks.get(semantic_job)["result"]["semantic_confirmation"]["status"], "approve")

    def test_backend_pending_view_supports_legacy_and_filters_origin_records(self):
        state = {
            "pending_confirmation": {"proposal": {"proposal_id": "legacy", "name": "旧建议"},
                                     "origin_request_id": "origin", "origin_record": {"private": "hidden"}},
            "pending_semantic_proposals": {"meaning": {"id": "meaning", "title": "定义",
                                                       "content": "内容", "origin_request_id": "origin",
                                                       "private_path": "/private"}},
        }
        response = pending_view(state)
        self.assertEqual(response["skills"][0]["proposal_id"], "legacy")
        self.assertNotIn("hidden", json.dumps(response))
        self.assertNotIn("/private", json.dumps(response))
