import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from bot import Transport
from bridge import MockFiles
from delivery_errors import DeliveryAPIError, diagnostics
from mock_demo import ACTOR, setup
from retry_delivery import retry_once


class DeliveryDiagnosticsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.gateway = setup(Path(temporary.name))
        self.job = self.gateway.submit(ACTOR, "private", "one", "one", "Mock", "Mock")
        self.gateway.work(MockFiles())

    def test_upload_code_is_retained_without_sdk_message_and_retry_only_sends_file(self):
        with self.gateway.db() as db:
            rows = db.execute("SELECT id,payload FROM outbox ORDER BY rowid").fetchall()
            files = [r["id"] for r in rows if json.loads(r["payload"])["type"] == "file"]
            for row in rows:
                if row["id"] not in files:
                    db.execute("UPDATE outbox SET receipt='existing' WHERE id=?", (row["id"],))
            db.execute("UPDATE outbox SET attempts=5 WHERE id=?", (files[0],))
        calls = []
        fail_upload = [True]
        fail_message = [True]

        def upload(request):
            calls.append("upload")
            if fail_upload[0]:
                return SimpleNamespace(success=lambda: False, code=99991672,
                                       msg="secret token must not be persisted")
            return SimpleNamespace(success=lambda: True, data=SimpleNamespace(file_key="private-key"))

        def send(request):
            calls.append("message")
            if fail_message[0]:
                return SimpleNamespace(success=lambda: False, code=230001)
            return SimpleNamespace(success=lambda: True, data=SimpleNamespace(message_id="receipt"))

        client = SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(
            file=SimpleNamespace(create=upload), message=SimpleNamespace(create=send))))
        transport = Transport(client, self.gateway.files, ACTOR.app)
        first = retry_once(self.gateway, transport, files[0])
        self.assertEqual((first["error_operation"], first["api_error_code"]), ("file_upload", 99991672))
        self.assertEqual(retry_once(self.gateway, transport, files[1])["blocked_by"], files[0])
        fail_upload[0] = False
        second = retry_once(self.gateway, transport, files[0])
        self.assertEqual((second["error_operation"], second["api_error_code"]), ("file_message_create", 230001))
        fail_message[0] = False
        self.assertTrue(retry_once(self.gateway, transport, files[0])["delivered"])
        self.assertTrue(retry_once(self.gateway, transport, files[0])["already_delivered"])
        self.assertEqual(calls, ["upload", "upload", "message", "message"])
        self.assertFalse(self.gateway.work(MockFiles()))
        with self.gateway.db() as db:
            text = json.dumps([dict(row) for row in db.execute("SELECT * FROM outbox")])
        self.assertNotIn("secret token", text)
        self.assertNotIn("private-key", text)

    def test_generic_exception_does_not_persist_untrusted_attributes(self):
        class Failure:
            def deliver(self, *args):
                error = RuntimeError("sensitive raw response")
                error.operation = "sensitive operation"
                error.code = "secret"
                raise error

        self.gateway.send(Failure())
        with self.gateway.db() as db:
            row = db.execute("SELECT * FROM outbox ORDER BY rowid LIMIT 1").fetchone()
        self.assertEqual(row["error_type"], "RuntimeError")
        self.assertIsNone(row["error_operation"])
        self.assertIsNone(row["api_error_code"])
        self.assertEqual(diagnostics(DeliveryAPIError("raw secret", "secret")), ("unknown", None))

    def test_target_retry_checks_current_authorization_before_network(self):
        with self.gateway.db() as db:
            target = db.execute("SELECT id FROM outbox ORDER BY rowid LIMIT 1").fetchone()[0]
        path = self.gateway.directory.path
        config = json.loads(path.read_text())
        config["people"] = []
        path.write_text(json.dumps(config))

        class NeverSend:
            def deliver(self, *args):
                raise AssertionError("Revoked user must not receive data")

        result = retry_once(self.gateway, NeverSend(), target)
        self.assertTrue(result["authorization_changed"])
