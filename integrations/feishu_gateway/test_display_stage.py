import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from bot import Transport
from bridge import MockFiles, Pilot
from configuration import bridge_from_environment
from demo_scenarios import DemoScenarios
from gateway import DemoDirectory, Gateway
from mock_demo import ACTOR
from presentation import CARD_BUDGET, card_bytes, needs_source_file, plan_messages
from result_status import BackendCallError, describe_result
from table_rendering import blocks
from task_api import Tasks


def planned(text, kind="answer", **fields):
    return plan_messages(dict(type=kind, text=text, _plan_version=3, **fields))


def markdown_text(parts):
    return "".join(element["content"] for _, content in parts
                   for element in content["elements"] if element["tag"] == "markdown")


class DisplayStageTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.gateway = Gateway(self.root / "jobs.sqlite", DemoDirectory(ACTOR.tenant, ACTOR.app))
        self.tasks = Tasks(self.gateway, ACTOR)

    def ask(self, question, key="one"):
        job = self.tasks.submit(question, key)
        self.gateway.work(DemoScenarios())
        return job, self.tasks.get(job)

    def test_native_table_retains_text_columns_leading_zero_null_empty_and_order(self):
        text = "说明\n\n| 编号 | 值 | 值 |\n| --- | :---: | ---: |\n| 00123 | 0 | NULL |\n| 00200 | | 空列 |\n\n后文\n"
        parts = planned(text)
        self.assertEqual(len(parts), 1)
        elements = parts[0][1]["elements"]
        table = next(element for element in elements if element["tag"] == "table")
        self.assertEqual([column["name"] for column in table["columns"]], ["c0", "c1", "c2"])
        self.assertTrue(all(column["data_type"] == "text" for column in table["columns"]))
        self.assertEqual(table["rows"], [{"c0": "00123", "c1": "0", "c2": "NULL"},
                                          {"c0": "00200", "c1": "", "c2": "空列"}])
        self.assertEqual(elements[0]["content"], "说明\n\n")
        self.assertEqual(elements[-1]["content"], "\n后文\n")
        legacy = plan_messages(dict(type="answer", text=text, _plan_version=2))
        self.assertFalse(any(e["tag"] == "table" for e in legacy[0][1]["elements"]))

    def test_ambiguous_or_fenced_tables_are_kept_as_original_text(self):
        cases = ["```md\n| A | B |\n| --- | --- |\n| 0 | NULL |\n```\n",
                 "| A | B |\n| --- | --- |\n| `a|b` | NULL |\n",
                 "| A | B |\n| --- | --- |\n| a\\|b | NULL |\n",
                 "| A | B |\n| --- | --- |\n| valid | 0 |\n| wrong | row | length |\n"]
        for text in cases:
            with self.subTest(text=text):
                self.assertFalse(any(block["kind"] == "table" for block in blocks(text)))
                self.assertEqual(markdown_text(planned(text)), text)

    def test_long_table_keeps_every_row_and_never_silently_drops_columns(self):
        text = "| 编号 | 原值 |\n| --- | --- |\n" + "".join(
            "| {:04d} | {} |\n".format(index, "中文规格" * 15) for index in range(120))
        parts = planned(text)
        rows = [row for _, content in parts for element in content["elements"]
                if element["tag"] == "table" for row in element["rows"]]
        self.assertEqual([row["c0"] for row in rows], ["{:04d}".format(index) for index in range(120)])
        self.assertTrue(all(card_bytes(content) <= CARD_BUDGET for _, content in parts))
        wide = "| " + " | ".join("列" + str(i) for i in range(51)) + " |\n"
        wide += "| " + " | ".join(["---"] * 51) + " |\n| " + " | ".join(["0"] * 51) + " |\n"
        self.assertEqual(markdown_text(planned(wide)), wide)

    def test_long_unicode_text_is_numbered_bounded_and_exact(self):
        text = ('完整原话😀NULL 0\n"引号"\\反斜线\n' * 1000)
        parts = planned(text)
        self.assertGreater(len(parts), 1)
        self.assertEqual(markdown_text(parts), text)
        for index, (_, content) in enumerate(parts, 1):
            self.assertIn("{}/{}".format(index, len(parts)), content["header"]["title"]["content"])
            self.assertLessEqual(card_bytes(content), CARD_BUDGET)
        suggestion = planned(text, "suggestion", tokens=["confirm", "ignore"], request_id="source")
        self.assertEqual(markdown_text(suggestion[:-1]), text)
        actions = suggestion[-1][1]["elements"][-1]["actions"]
        self.assertEqual([item["value"]["wenshu_token"] for item in actions], ["confirm", "ignore"])

    def test_long_answer_source_file_is_exact_owned_and_idempotent(self):
        job, response = self.ask("/demo long")
        original = response["result"]["answer"]
        metadata = next(file for file in response["files"] if file["format"] == "md")
        self.assertEqual(metadata["content_kind"], "answer_text")
        self.assertIsNone(metadata["total_rows"])
        with self.gateway.files.open(metadata["file_id"], job) as stream:
            self.assertEqual(stream.read(), original.encode("utf-8"))
        self.assertEqual(self.gateway.files.export_text(job, original)["file_id"], metadata["file_id"])
        with self.assertRaises(PermissionError):
            self.gateway.files.owned(metadata["file_id"], "foreign-job")
        self.assertIn("长正文结束", original)
        self.assertTrue(needs_source_file(original))

    def test_partial_and_incomplete_preview_are_different_from_success(self):
        for index, (scenario, title, outcome) in enumerate([
                ("partial", "部分完成", "partial"), ("incomplete", "待续审核", "incomplete"),
                ("preview", "仅预览", "preview")]):
            job, response = self.ask("/demo " + scenario, str(index))
            state = next(event for event in response["events"] if event["type"] == "result_status")
            self.assertEqual((state["title"], state["outcome"]), (title, outcome))
            self.assertEqual(response["result"]["status"], outcome)
            if scenario == "partial":
                self.assertIn("A=0，B=NULL", response["result"]["answer"])
            if scenario == "incomplete":
                self.assertIn("/resume " + job, state["text"])
                decision = self.tasks.submit("/resume " + job, "resume")
                self.gateway.work(DemoScenarios())
                self.assertEqual(self.tasks.get(decision)["result"]["new_business_queries"], 0)

    def test_denied_exception_and_followup_error_do_not_turn_into_zero_or_leak_details(self):
        for index, (scenario, outcome) in enumerate([
                ("denied", "denied"), ("error", "error"), ("followup-error", "followup_error")]):
            _, response = self.ask("/demo " + scenario, str(index))
            state = next(event for event in response["events"] if event["type"] == "result_status")
            self.assertEqual(state["outcome"], outcome)
            self.assertNotIn("private", json.dumps(response))
            if scenario == "followup-error":
                self.assertEqual(response["phase"], "followup_interrupted")
                self.assertIn("已核验A=0", response["result"]["answer"])
            else:
                self.assertNotIn("answer", response["result"])

    def test_status_metadata_does_not_echo_unknown_reason_or_audit_draft(self):
        result = dict(status="success", answer_completion={"status": "partial", "reason": "secret raw error", "draft": "private"},
                      review_pending={"cause": "secret cause", "draft": "private"})
        display = describe_result(result, "job")
        self.assertEqual(display["outcome"], "incomplete")
        self.assertNotIn("secret", json.dumps(display))
        self.assertNotIn("private", json.dumps(display))
        self.assertNotIn("查询成功", display["text"])
        self.assertEqual(describe_result({"status": "success", "result_released": False}, "job")["outcome"], "unreleased")

    def test_status_is_sent_after_answer_even_if_an_earlier_file_is_exhausted(self):
        job = self.tasks.submit("Mock", "one")
        with self.gateway.db() as db:
            self.gateway.emit(db, job, "answer", text="Mock · 仅部分完成 A=0 B=NULL")
            file_id = self.gateway.emit(db, job, "file", text="pending.csv", file_id="pending")
            db.execute("UPDATE outbox SET attempts=5 WHERE id=?", (file_id,))
            self.gateway.emit(db, job, "result_status", title="部分完成", text="Mock · 剩余内容未完成", outcome="partial")
        calls = []
        class Sender:
            def deliver(self, chat, key, payload):
                calls.append(payload["type"])
                return "receipt"
        while self.gateway.send(Sender()):
            pass
        self.assertEqual(calls, ["accepted", "answer", "result_status"])
        with self.gateway.db() as db:
            self.assertIsNone(db.execute("SELECT receipt FROM outbox WHERE id=?", (file_id,)).fetchone()[0])

    def test_file_retry_exhaustion_reports_once_without_recursive_failure_notices(self):
        job = self.tasks.submit("Mock", "one")
        with self.gateway.db() as db:
            db.execute("UPDATE outbox SET receipt='accepted' WHERE job=?", (job,))
            file_id = self.gateway.emit(db, job, "file", text="file.csv", file_id="file")
            db.execute("UPDATE outbox SET attempts=4 WHERE id=?", (file_id,))
        class Failure:
            def deliver(self, *args):
                raise OSError("secret raw API details")
        self.gateway.clock = lambda: 1000
        self.gateway.send(Failure())
        with self.gateway.db() as db:
            warning = db.execute("SELECT * FROM outbox WHERE message_kind='result_status'").fetchone()
            self.assertEqual(json.loads(warning["payload"])["outcome"], "delivery_error")
            self.assertNotIn("secret", warning["payload"])
            db.execute("UPDATE outbox SET attempts=4 WHERE id=?", (warning["id"],))
        self.gateway.send(Failure())
        with self.gateway.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM outbox WHERE message_kind='result_status'").fetchone()[0], 1)

    def test_retry_uses_persisted_plan_and_same_uuid_after_renderer_changes(self):
        job = self.tasks.submit("Mock", "one")
        text = "保留完整正文😀NULL 0\n" * 1500
        with self.gateway.db() as db:
            db.execute("UPDATE outbox SET receipt='accepted' WHERE job=?", (job,))
            self.gateway.emit(db, job, "answer", text=text)
        calls = []
        fail = [True]
        def create(request):
            body = request.request_body
            calls.append((body.uuid, json.loads(body.content)))
            if len(calls) == 2 and fail[0]:
                return SimpleNamespace(success=lambda: False, code=1)
            return SimpleNamespace(success=lambda: True, data=SimpleNamespace(message_id=body.uuid))
        client = SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(message=SimpleNamespace(create=create))))
        self.gateway.clock = lambda: 1000
        self.gateway.send(Transport(client, gateway=self.gateway))
        reopened = Gateway(self.gateway.path, self.gateway.directory, clock=lambda: 1003)
        fail[0] = False
        with patch("presentation.plan_messages", side_effect=AssertionError("Must use stored plan")):
            self.assertTrue(reopened.send(Transport(client, gateway=reopened)))
        self.assertEqual(sum(key == calls[0][0] for key, _ in calls), 1)
        self.assertEqual(sum(key == calls[1][0] for key, _ in calls), 2)
        self.assertEqual(markdown_text([("interactive", c) for i, (_, c) in enumerate(calls) if i != 1]), text)

    def test_demo_controls_are_synthetic_only(self):
        with patch.dict("os.environ", {"BRIDGE_MODE": "demo"}):
            self.assertIsInstance(bridge_from_environment(), DemoScenarios)
        with patch.dict("os.environ", {"BRIDGE_MODE": "mock-files"}):
            self.assertNotIsInstance(bridge_from_environment(), DemoScenarios)
        with self.assertRaises(PermissionError):
            DemoScenarios().ask("/demo error", {"role": "employee"}, ACTOR, None, False, lambda event: None)

    def test_child_errors_are_allowlisted_without_raw_exception_or_env(self):
        root = self.root / "backend-fixture"
        (root / ".venv/bin").mkdir(parents=True)
        (root / ".venv/bin/python").symlink_to(sys.executable)
        package = root / "src/wenshu/v2"
        package.mkdir(parents=True)
        (package.parent / "__init__.py").write_text("")
        (package / "__init__.py").write_text("")
        (package / "context.py").write_text('class Memory: pass\ndef identity(*args): return {}\n')
        (package / "agent.py").write_text(
            'class QueryError(Exception):\n    code="permission_denied"\n'
            'def ask(**kwargs):\n    raise QueryError("secret key and internal SQL")\n')
        with self.assertRaises(BackendCallError) as caught:
            Pilot(root).call("ask", {}, lambda event: None)
        self.assertEqual(caught.exception.code, "permission_denied")
        self.assertNotIn("secret", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
