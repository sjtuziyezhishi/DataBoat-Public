import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from report_agent.evidence.index import NormalizedEvidenceIndex


ROOT = Path(__file__).resolve().parents[2]
U9 = Path(__file__).parent / "fixtures" / "u9_dictionary_minimal.json"
U8 = Path(__file__).parent / "fixtures" / "u8_schema"
MANIFEST = Path(__file__).parent / "fixtures" / "demo_manifest_minimal.json"


class EvidenceCLITests(unittest.TestCase):
    def test_build_and_preflight_are_offline_and_sanitized(self):
        with tempfile.TemporaryDirectory() as folder:
            index_path = Path(folder) / "index.json"
            built = subprocess.run([
                sys.executable, str(ROOT / "scripts" / "build_evidence_index.py"),
                "--u9-json", str(U9), "--u8-export-dir", str(U8),
                "--output", str(index_path), "--allow-external-output",
            ], cwd=ROOT, text=True, capture_output=True, check=True)
            summary = json.loads(built.stdout)
            self.assertFalse(summary["codex_invoked"])
            self.assertGreater(summary["record_count"], 0)
            NormalizedEvidenceIndex.load(index_path)

            checked = subprocess.run([
                sys.executable, str(ROOT / "scripts" / "preflight_retrieval.py"),
                "--index", str(index_path), "--manifest", str(MANIFEST),
                "--request", "客户应收到期日期", "--budget", "4",
            ], cwd=ROOT, text=True, capture_output=True, check=True)
            result = json.loads(checked.stdout)
            self.assertEqual(result["report_id"], "demo-receivables")
            self.assertFalse(result["codex_invoked"])
            self.assertNotIn("sql", checked.stdout.lower())


if __name__ == "__main__":
    unittest.main()
