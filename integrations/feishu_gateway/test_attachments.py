import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from bot import Transport
from bridge import MockFiles
from mock_demo import ACTOR, setup


class AttachmentTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.gateway = setup(Path(temporary.name))

    def create_files(self):
        job = self.gateway.submit(ACTOR, "private", "one", "one", "看九月", "看九月")
        self.gateway.work(MockFiles())
        with self.gateway.db() as db:
            rows = db.execute("SELECT * FROM attachments ORDER BY format").fetchall()
        return job, rows

    def test_complete_exports_preserve_columns_null_empty_zero_and_quotes(self):
        job, rows = self.create_files()
        self.assertEqual(len(rows), 2)
        csv_file, jsonl_file = rows
        with self.gateway.files.open(jsonl_file["id"], job) as stream:
            documents = [json.loads(line) for line in stream]
        self.assertEqual(documents[0]["total_rows"], 3)
        self.assertEqual(documents[1], ["A", 0, None])
        self.assertEqual(documents[2], ["B", None, ""])
        with self.gateway.files.open(csv_file["id"], job) as stream:
            records = list(csv.reader(io.StringIO(stream.read().decode("utf-8-sig"))))
        self.assertEqual(len(records), 4)
        self.assertEqual(records[1], ["A", "0", ""])
        self.assertEqual(records[3][0], "含逗号,与换行\n")

    def test_rejects_foreign_job_path_and_changed_authorization(self):
        job, rows = self.create_files()
        identity = rows[0]["id"]
        with self.assertRaises(PermissionError):
            self.gateway.files.owned(identity, "other-job")
        with self.assertRaises(PermissionError):
            self.gateway.files.owned("/etc/passwd", job)
        path = self.gateway.directory.path
        config = json.loads(path.read_text())
        config["people"] = []
        path.write_text(json.dumps(config))
        with self.assertRaises(PermissionError):
            self.gateway.files.owned(identity, job)

    def test_changed_bytes_and_symlinks_fail_before_upload(self):
        job, rows = self.create_files()
        identity = rows[0]["id"]
        path = self.gateway.files.folder / identity
        original = path.read_bytes()
        path.write_bytes(original + b"tampered")
        with self.assertRaises(ValueError):
            with self.gateway.files.open(identity, job):
                pass
        path.unlink()
        target = path.with_name("external")
        target.write_bytes(original)
        path.symlink_to(target)
        with self.assertRaises(OSError):
            with self.gateway.files.open(identity, job):
                pass

    def test_preview_export_failure_keeps_delivered_answer(self):
        class Preview(MockFiles):
            def ask(self, question, grant, actor, session, progress, emit):
                emit(dict(type="answer", answer="Mock · 已有答案", request_id="one", session_id="session"))
                emit(dict(type="table_export", request_id="one", table_id="preview",
                          complete=False, columns=["A"], rows=[[0]], total_rows=100))
                return dict(answer="Mock · 已有答案", request_id="one", session_id="session", status="partial")

        job = self.gateway.submit(ACTOR, "private", "one", "one", "看九月", "看九月")
        self.gateway.work(Preview())
        with self.gateway.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM attachments").fetchone()[0], 0)
            record = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
        self.assertEqual(record["state"], "done")
        self.assertEqual(json.loads(record["result"])["answer"], "Mock · 已有答案")

    def test_upload_then_message_failure_reuses_upload_and_does_not_rerun_backend(self):
        job, rows = self.create_files()
        uploads, sent = [], []
        fail = [True]
        now = [1000.0]
        self.gateway.clock = lambda: now[0]

        def upload(request):
            body = request.request_body
            uploads.append(body.file.read())
            return SimpleNamespace(success=lambda: True,
                                   data=SimpleNamespace(file_key="file-" + str(len(uploads))))

        def send(request):
            body = request.request_body
            if body.msg_type == "file":
                sent.append(body.uuid)
                if fail[0]:
                    fail[0] = False
                    return SimpleNamespace(success=lambda: False)
            return SimpleNamespace(success=lambda: True, data=SimpleNamespace(message_id=body.uuid))

        client = SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(
            file=SimpleNamespace(create=upload), message=SimpleNamespace(create=send))))
        transport = Transport(client, self.gateway.files, ACTOR.app)
        while self.gateway.send(transport):
            pass
        self.assertEqual(len(uploads), 1)
        now[0] += 3
        while self.gateway.send(transport):
            pass
        self.assertEqual(len(uploads), 2)  # CSV once, JSONL once.
        self.assertEqual(sent[0], sent[1])
        self.assertFalse(self.gateway.work(MockFiles()))
        with self.gateway.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM outbox WHERE receipt IS NULL").fetchone()[0], 0)
        self.assertIsNone(self.gateway.files.upload_key(rows[0]["id"], job, "another-app"))

    def test_repeated_complete_snapshot_enqueues_each_file_once(self):
        class Repeat(MockFiles):
            def ask(self, question, grant, actor, session, progress, emit):
                def repeated(event):
                    emit(event)
                    if event["type"] == "table_export":
                        emit(event)
                return super().ask(question, grant, actor, session, progress, repeated)

        self.gateway.submit(ACTOR, "private", "one", "one", "看九月", "看九月")
        self.gateway.work(Repeat())
        with self.gateway.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM attachments").fetchone()[0], 2)
            count = db.execute("SELECT count(*) FROM attachment_deliveries").fetchone()[0]
            self.assertEqual(count, 2)

    def test_task_api_exposes_metadata_without_local_paths_or_upload_keys(self):
        from task_api import Tasks
        job, rows = self.create_files()
        self.gateway.files.remember_upload(rows[0]["id"], job, ACTOR.app, "private-upload-key")
        result = Tasks(self.gateway, ACTOR).get(job)
        self.assertEqual(len(result["files"]), 2)
        serialized = json.dumps(result)
        self.assertNotIn(str(self.gateway.files.folder), serialized)
        self.assertNotIn("private-upload-key", serialized)
