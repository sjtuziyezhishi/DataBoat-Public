import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from bridge import Pilot


class BridgeHealthTest(unittest.TestCase):
    def test_health_uses_child_interpreter_without_identity_or_ask_calls(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / ".venv/bin").mkdir(parents=True)
            (root / ".venv/bin/python").symlink_to(sys.executable)
            package = root / "src/wenshu"
            for name in ("", "v2", "evaluation"):
                directory = package / name
                directory.mkdir(parents=True, exist_ok=True)
                (directory / "__init__.py").write_text("")
            (package / "v2/agent.py").write_text(
                'print("backend diagnostic kept off the IPC channel")\n'
                'def ask(question,subject=None):\n'
                '    raise AssertionError("health must not ask")\n')
            (package / "v2/resume.py").write_text(
                'def resume_review(request_id,subject):\n'
                '    raise AssertionError("health must not resume")\n')
            (package / "evaluation/workflow.py").write_text(
                'def source_fingerprint():\n    return "fixture-fingerprint"\n')
            # There is deliberately no context.py. Health must not resolve a
            # grant or instantiate Memory (and consequently Redis).
            result = Pilot(root).health()
            self.assertEqual(result["source_fingerprint"], "fixture-fingerprint")
            self.assertFalse(result["business_request_started"])
            self.assertEqual(result["ask_parameters"], ["question", "subject"])
            entry = Path(__file__).with_name("bridge.py")
            run = subprocess.run([sys.executable, "-B", str(entry), "--check-backend", str(root)],
                                 capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 0)
            self.assertEqual(json.loads(run.stdout), result)
