import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from bot import Transport
from gateway import Gateway
from mock_demo import ACTOR, setup


class ProgressTest(unittest.TestCase):
    def test_same_job_updates_card_across_sender_restart_and_retries(self):
        with tempfile.TemporaryDirectory() as folder:
            gateway = setup(Path(folder))
            now = [1000.0]
            gateway.clock = lambda: now[0]
            job = gateway.submit(ACTOR, "private", "one", "one", "看九月", "看九月")
            created, patched = [], []
            fail = [True]

            def create(request):
                created.append(request.request_body.msg_type)
                return SimpleNamespace(success=lambda: True,
                                       data=SimpleNamespace(message_id="message-" + str(len(created))))

            def patch(request):
                patched.append((request.message_id, json.loads(request.request_body.content)))
                if fail[0]:
                    fail[0] = False
                    return SimpleNamespace(success=lambda: False)
                return SimpleNamespace(success=lambda: True)

            client = SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(
                message=SimpleNamespace(create=create, patch=patch))))
            with gateway.db() as db:
                gateway.emit(db, job, "progress", text="Mock · 读取证据")
                gateway.emit(db, job, "progress", text="Mock · 审核答案")
            transport = Transport(client, gateway=gateway)
            while gateway.send(transport):
                pass
            self.assertEqual(created, ["text", "interactive"])
            self.assertEqual(len(patched), 1)
            now[0] += 3
            reopened = Gateway(gateway.path, gateway.directory, clock=lambda: now[0])
            transport = Transport(client, gateway=reopened)
            while reopened.send(transport):
                pass
            self.assertEqual(created, ["text", "interactive"])
            self.assertEqual([message for message, _ in patched], ["message-2", "message-2"])
            self.assertEqual(patched[-1][1]["elements"][0]["content"], "Mock · 审核答案")
            with reopened.db() as db:
                self.assertEqual(db.execute("SELECT message_id FROM progress_cards").fetchone()[0], "message-2")
