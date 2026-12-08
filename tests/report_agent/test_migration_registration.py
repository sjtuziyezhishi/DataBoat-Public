import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.register_migration_report import register_report


FIXTURE = Path(__file__).parent / "fixtures" / "minimal_report.cpt"


class MigrationRegistrationTests(unittest.TestCase):
    def test_manifest_is_sanitized_and_references_protected_source(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "manifest.json"
            manifest = register_report(
                source_path=FIXTURE,
                report_id="m1",
                target_system="U9",
                protected_source_ref="enterprise://reports/m1.cpt",
                output_path=output,
            )

            saved = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(manifest, saved)
            self.assertEqual(saved["report_id"], "m1")
            self.assertEqual(saved["dataset_count"], 2)
            self.assertEqual(saved["sql_query_count"], 1)
            self.assertEqual(saved["protected_source_ref"], "enterprise://reports/m1.cpt")
            self.assertNotIn("source_path", saved)
            serialized = json.dumps(saved)
            self.assertNotIn("SELECT", serialized.upper())
            self.assertNotIn("query", saved["datasets"][0])
            self.assertIn("query_sha256", saved["datasets"][0])

    def test_registration_requires_explicit_protected_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                register_report(FIXTURE, "m1", "U9", "", Path(directory) / "x.json")

    def test_script_runs_directly_from_repository_root(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "manifest.json"
            script = Path(__file__).parents[2] / "scripts" / "register_migration_report.py"
            completed = subprocess.run(
                [
                    sys.executable,
                    str(script),
                    "--source",
                    str(FIXTURE),
                    "--report-id",
                    "m1",
                    "--protected-source-ref",
                    "enterprise://reports/m1.cpt",
                    "--output",
                    str(output),
                ],
                cwd=Path(__file__).parents[2],
                capture_output=True,
                text=True,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertTrue(output.exists())


if __name__ == "__main__":
    unittest.main()
