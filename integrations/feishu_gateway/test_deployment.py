import ast
import hashlib
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from build_release import build
from configuration import bridge_from_environment, load_config
from mock_demo import ACTOR, setup


class DeploymentTest(unittest.TestCase):
    def test_release_manifest_and_python310_syntax(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = build(folder)
            with tarfile.open(archive) as bundle:
                members = bundle.getmembers()
                names = {m.name for m in members}
                manifest = json.load(bundle.extractfile("feishu_frontend/MANIFEST.json"))
                self.assertIn("feishu_frontend/service.example.json", names)
                self.assertEqual(len(names), len(manifest) + 1)
                self.assertFalse(any(m.issym() or ".." in Path(m.name).parts for m in members))
                self.assertFalse(any("/private/" in name or "/.venv/" in name for name in names))
                for name, digest in manifest.items():
                    contents = bundle.extractfile("feishu_frontend/" + name).read()
                    self.assertEqual(hashlib.sha256(contents).hexdigest(), digest)
                    if name.endswith(".py"):
                        ast.parse(contents, feature_version=(3, 10))

    def test_configuration_paths_are_relative_to_config_and_unknown_mode_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "service.json"
            path.write_text(json.dumps({"GATEWAY_DB": "state/jobs.sqlite", "BRIDGE_MODE": "mock"}))
            values = load_config(path)
            self.assertEqual(values["GATEWAY_DB"], str((Path(folder) / "state/jobs.sqlite").resolve()))
            path.write_text('{"PATH":"unexpected-system-setting"}')
            with self.assertRaises(ValueError):
                load_config(path)
        with patch.dict(os.environ, {"BRIDGE_MODE": "typo"}, clear=True):
            with self.assertRaises(ValueError):
                bridge_from_environment()

    def test_foreground_worker_launcher_and_duplicate_worker_lock(self):
        root = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            gateway = setup(directory)
            config = directory / "service.json"
            config.write_text(json.dumps({
                "FEISHU_DIRECTORY": "directory.json",
                "GATEWAY_DB": "jobs.sqlite", "BRIDGE_MODE": "mock",
            }))
            command = [sys.executable, "-B", str(root / "run.py"), "--config", str(config),
                       "--service", "worker"]
            job = gateway.submit(ACTOR, "mock-chat", "one", "one", "查看九月", "查看九月")
            with subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as worker:
                try:
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline:
                        with gateway.db() as db:
                            state = db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()[0]
                        if state == "done":
                            break
                        self.assertIsNone(worker.poll())
                        time.sleep(0.05)
                    self.assertEqual(state, "done")
                    duplicate = subprocess.run(command, capture_output=True, text=True, timeout=10)
                    self.assertNotEqual(duplicate.returncode, 0)
                    self.assertIsNone(worker.poll())
                finally:
                    worker.terminate()
                    worker.wait(timeout=5)
