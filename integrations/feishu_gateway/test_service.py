import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from gateway import Gateway
from mock_demo import ACTOR, setup
from service import Runtime, request


class ServiceTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.gateway = setup(self.folder)
        self.config = self.folder / "service.json"
        self.config.write_text(json.dumps({"FEISHU_DIRECTORY": "directory.json",
                                          "GATEWAY_DB": "jobs.sqlite", "BRIDGE_MODE": "mock"}))
        self.state = self.folder / "state"
        self.base = [sys.executable, "-B", str(Path(__file__).with_name("service.py")),
                     "--config", str(self.config), "--service", "worker", "--state-dir", str(self.state)]
        self.addCleanup(self.shutdown)

    def command(self, action, wait=5):
        result = subprocess.run([*self.base, action, "--wait", str(wait)],
                                capture_output=True, text=True, timeout=20)
        self.assertTrue(result.stdout, result.stderr)
        return result.returncode, json.loads(result.stdout)

    def shutdown(self):
        if self.state.exists():
            self.command("stop")

    def wait_job(self, job):
        until = time.monotonic() + 5
        while time.monotonic() < until:
            with self.gateway.db() as db:
                row = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
            if row["state"] == "done":
                return row
            time.sleep(0.05)
        self.fail("Detached worker did not finish persisted job")

    def test_detached_worker_survives_cli_duplicate_start_and_private_logs(self):
        code, started = self.command("start")
        self.assertEqual(code, 0, started)
        self.assertEqual(started["status"], "running")
        self.assertFalse(started["connection_verified"])
        pid = started["pid"]
        self.assertEqual(os.getsid(pid), pid)
        os.kill(pid, signal.SIGHUP)
        self.assertEqual(self.command("status")[1]["status"], "running")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(str(self.state / "s"))
            client.sendall(b'{"token":"wrong-instance","command":"stop"}\n')
            self.assertEqual(json.loads(client.recv(4096)), {"status": "unauthorized"})
        self.assertEqual(self.command("status")[1]["pid"], pid)
        # start CLI has already exited, then a new process/session submits work.
        job = self.gateway.submit(ACTOR, "private", "one", "one", "Mock问句", "Mock问句")
        self.assertEqual(self.wait_job(job)["state"], "done")
        _, duplicate = self.command("start")
        self.assertEqual(duplicate["pid"], pid)
        self.assertEqual(duplicate["start"], "already_running_or_unresponsive")
        self.assertEqual(self.command("stop")[1]["status"], "stopped")
        self.assertEqual(self.command("status")[1]["status"], "stopped")
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)
        for name in ("state.json", "events.jsonl"):
            self.assertEqual((self.state / name).stat().st_mode & 0o777, 0o600)
        logs = (self.state / "events.jsonl").read_text()
        self.assertIn('"event": "runtime_ready"', logs)
        self.assertIn('"event": "process_exited"', logs)
        self.assertNotIn("Mock问句", logs)
        self.assertNotIn('"token"', logs)
        # A stale PID record must never cause a signal to an unrelated process.
        stale = json.loads((self.state / "state.json").read_text())
        stale["pid"] = os.getpid()
        (self.state / "state.json").write_text(json.dumps(stale))
        self.assertEqual(self.command("stop")[1]["status"], "stopped")

    def test_recovery_keeps_answer_ids_and_does_not_rerun_interrupted_ask(self):
        interrupted = self.gateway.submit(ACTOR, "private", "old", "old", "旧任务", "旧任务")
        queued = self.gateway.submit(ACTOR, "private", "new", "new", "新任务", "新任务")
        with self.gateway.db() as db:
            db.execute("""UPDATE jobs SET state='running',phase='followup',result=?,request_id=?,
                          backend_session_id=? WHERE id=?""",
                       (json.dumps({"answer": "Mock · 已交付答案"}), "original-request", "original-session", interrupted))
            db.execute("UPDATE outbox SET receipt='original-receipt' WHERE job=?", (interrupted,))
        self.assertEqual(self.command("start")[0], 0)
        self.wait_job(queued)
        self.command("stop")
        with self.gateway.db() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (interrupted,)).fetchone()
            self.assertEqual((row["state"], row["phase"]), ("interrupted", "followup_interrupted"))
            self.assertEqual((row["request_id"], row["backend_session_id"]), ("original-request", "original-session"))
            self.assertEqual(json.loads(row["result"])["answer"], "Mock · 已交付答案")
            self.assertEqual(db.execute("SELECT count(*) FROM backend_events WHERE job=?", (interrupted,)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM outbox WHERE job=?", (interrupted,)).fetchone()[0], 2)
        self.assertEqual(self.gateway.submit(ACTOR, "private", "old", "old", "旧任务", "旧任务"), interrupted)
        self.assertEqual(self.command("start")[0], 0)
        self.command("stop")
        with self.gateway.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM outbox WHERE job=?", (interrupted,)).fetchone()[0], 2)
        sent = []

        class Sender:
            def deliver(self, chat, key, payload):
                sent.append(key)
                return "receipt"

        while self.gateway.send(Sender()):
            pass
        with self.gateway.db() as db:
            old = db.execute("SELECT receipt FROM outbox WHERE job=? ORDER BY rowid LIMIT 1", (interrupted,)).fetchone()[0]
        self.assertEqual(old, "original-receipt")

    def test_abandoned_running_job_is_interrupted_without_fabricated_answer(self):
        job = self.gateway.submit(ACTOR, "private", "old", "old", "旧任务", "旧任务")
        with self.gateway.db() as db:
            db.execute("UPDATE jobs SET state='running',phase='running' WHERE id=?", (job,))
        self.command("start")
        self.command("stop")
        with self.gateway.db() as db:
            row = db.execute("SELECT state,phase,result FROM jobs WHERE id=?", (job,)).fetchone()
        self.assertEqual(tuple(row), ("interrupted", "interrupted", None))

    def test_stop_waits_for_inflight_operations_and_refuses_new_work(self):
        state = self.folder / "unit"
        state.mkdir()
        runtime = Runtime(state, "worker")
        self.addCleanup(runtime.handler.close)
        entered, release, exited = threading.Event(), threading.Event(), threading.Event()

        def work():
            entered.set()
            release.wait(timeout=5)
            return True

        calls = []
        with patch("service.os.kill", side_effect=lambda pid, sig: (calls.append((pid, sig)), exited.set())):
            thread = threading.Thread(target=runtime.wrap(work))
            thread.start()
            self.assertTrue(entered.wait(2))
            runtime.stop()
            self.assertEqual(runtime.snapshot()["status"], "draining")
            self.assertFalse(runtime.wrap(lambda: self.fail("New work during drain"))())
            self.assertFalse(exited.is_set())
            release.set()
            thread.join(timeout=2)
            self.assertTrue(exited.wait(2))
        self.assertEqual(calls, [(os.getpid(), signal.SIGTERM)])

    def test_bad_configuration_never_starts_and_logs_hide_values(self):
        self.config.write_text(json.dumps({"BRIDGE_MODE": "mock", "GATEWAY_DB": "jobs.sqlite"}))
        code, result = self.command("start")
        self.assertEqual(code, 1)
        self.assertEqual(result["start"], "preflight_failed")
        self.assertIn("FEISHU_DIRECTORY", result["report"]["missing_environment"])
        self.assertEqual(self.command("status")[1]["status"], "stopped")


if __name__ == "__main__":
    unittest.main()
