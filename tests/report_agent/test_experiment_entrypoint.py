import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "run_experiment_variant.py"


class ExperimentEntrypointTests(unittest.TestCase):
    def test_preflight_prints_normalized_controls_without_codex(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "experiment.json"
            path.write_text(json.dumps({
                "variant": "supervisor_b",
                "model": "gpt-6.1-sol",
                "reasoning_effort": "low",
                "retry_budget": 1,
                "max_rows": 1000,
            }), encoding="utf-8")
            completed = subprocess.run(
                [sys.executable, str(SCRIPT), "--config", str(path), "--preflight"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual(result["variant"], "supervisor_b")
        self.assertEqual(result["mode"], "preflight")
        self.assertFalse(result["codex_invoked"])

    def test_missing_config_fails_closed(self):
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "--config", "missing-experiment.json", "--preflight"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("configuration", completed.stderr.lower())


if __name__ == "__main__":
    unittest.main()
