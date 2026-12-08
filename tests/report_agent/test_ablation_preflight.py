import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
U9 = Path(__file__).parent / "fixtures" / "u9_dictionary_minimal.json"
MANIFEST = Path(__file__).parent / "fixtures" / "demo_manifest_minimal.json"


class AblationPreflightTests(unittest.TestCase):
    def test_emits_six_frozen_cells_without_model_call(self):
        with tempfile.TemporaryDirectory() as folder:
            index = Path(folder) / "index.json"
            subprocess.run([
                sys.executable, str(ROOT / "scripts" / "build_evidence_index.py"),
                "--u9-json", str(U9), "--output", str(index),
                "--allow-external-output",
            ], cwd=ROOT, capture_output=True, check=True)
            result = subprocess.run([
                sys.executable, str(ROOT / "scripts" / "preflight_ablation_case.py"),
                "--index", str(index), "--manifest", str(MANIFEST),
                "--request", "客户应收到期日期", "--budget", "4",
                "--model", "same-model", "--retry-budget", "1",
                "--execution-budget", "1",
            ], cwd=ROOT, text=True, capture_output=True, check=True)
            payload = json.loads(result.stdout)
            self.assertEqual(len(payload["cells"]), 6)
            self.assertEqual(len({cell["candidate_snapshot_hash"] for cell in payload["cells"]}), 1)
            self.assertEqual(len({cell["controls_fingerprint"] for cell in payload["cells"]}), 1)
            self.assertFalse(payload["codex_invoked"])
            self.assertFalse(payload["database_accessed"])


if __name__ == "__main__":
    unittest.main()
