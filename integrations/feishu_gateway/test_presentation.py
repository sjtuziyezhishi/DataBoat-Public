import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from bot import Transport
from gateway import Gateway
from mock_demo import ACTOR, setup
from presentation import TEXT_BUDGET, plan_messages


class PresentationTest(unittest.TestCase):
    def test_unicode_long_answer_is_complete_and_each_part_is_bounded(self):
        answer = ('| 客户😀 | NULL | 0 |\n"含引号"\\与换行\n' * 500)
        parts = plan_messages({"type": "answer", "text": answer})
        self.assertEqual("".join(content["text"] for kind, content in parts), answer)
        self.assertTrue(all(len(content["text"].encode()) <= TEXT_BUDGET for _, content in parts))

    def test_legacy_retry_keeps_original_part_boundaries(self):
        text = "😀数据" * 2500
        parts = plan_messages(dict(type="answer", text=text, _plan_version=1))
        self.assertEqual([part["text"] for _, part in parts],
                         [text[i:i + 1500] for i in range(0, len(text), 1500)])

    def test_long_suggestion_retains_all_text_and_confirmation_buttons(self):
        text = "Mock · 业务定义\n" * 1500
        tokens = ["approve-id", "reject-id"]
        parts = plan_messages(dict(type="suggestion", text=text, tokens=tokens, request_id="request"))
        self.assertEqual("".join(content["text"] for kind, content in parts if kind == "text"), text)
        actions = parts[-1][1]["elements"][-1]["actions"]
        self.assertEqual([a["value"]["wenshu_token"] for a in actions], tokens)

    def test_partial_send_resumes_after_database_reopen_without_resending_acknowledged_part(self):
        with tempfile.TemporaryDirectory() as folder:
            gateway = setup(Path(folder))
            gateway.clock = lambda: 1000.0
            job = gateway.submit(ACTOR, "private", "one", "one", "看九月", "看九月")
            calls = []
            fail = [False]

            def create(request):
                body = request.request_body
                calls.append((body.uuid, json.loads(body.content)))
                if fail[0] and len(calls) == 2:
                    return SimpleNamespace(success=lambda: False)
                return SimpleNamespace(success=lambda: True, data=SimpleNamespace(message_id=body.uuid))

            client = SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(message=SimpleNamespace(create=create))))
            transport = Transport(client)
            gateway.send(transport)  # accepted
            calls.clear()
            text = "Mock · 完整明细😀NULL 0\n" * 1500
            with gateway.db() as db:
                pending = gateway.emit(db, job, "answer", text=text)
                db.execute("UPDATE outbox SET plan_version=2 WHERE id=?", (pending,))
            fail[0] = True
            self.assertTrue(gateway.send(transport))
            self.assertEqual(len(calls), 2)
            first_uuid = calls[0][0]
            failed_uuid = calls[1][0]
            with gateway.db() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM outbox_parts").fetchone()[0], 2)

            reopened = Gateway(gateway.path, gateway.directory, clock=lambda: 1003.0)
            fail[0] = False
            self.assertTrue(reopened.send(transport))
            self.assertEqual(sum(key == first_uuid for key, _ in calls), 1)
            self.assertEqual(sum(key == failed_uuid for key, _ in calls), 2)
            # Failed call was not delivered. Concatenating successful parts is exact.
            successful = [content["text"] for index, (_, content) in enumerate(calls) if index != 1]
            self.assertEqual("".join(successful), text)
