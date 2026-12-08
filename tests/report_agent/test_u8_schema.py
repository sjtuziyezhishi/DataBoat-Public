import tempfile
import unittest
from pathlib import Path

from report_agent.evidence.u8_schema import U8SchemaError, read_u8_export


FIXTURE_DIR = Path(__file__).parent / "fixtures" / "u8_schema"


class U8SchemaTests(unittest.TestCase):
    def test_reads_table_fields_without_script_content(self):
        result = read_u8_export(FIXTURE_DIR)
        refs = {record.ref_id: record for record in result.records}
        self.assertIn("schema:u8:Sample_ReceivableDetail", refs)
        self.assertIn("schema:u8:Sample_ReceivableDetail:CustomerCode", refs)
        self.assertIn("客户编码", refs["schema:u8:Sample_ReceivableDetail:CustomerCode"].terms)
        self.assertFalse(any("never-index" in term for record in result.records for term in record.terms))
        self.assertTrue(result.coverage_complete)
        self.assertEqual(len(result.source_hash), 64)
        self.assertIn("schema:u8:Sample_PayableDetail", refs)
        self.assertIn("schema:u8:Sample_PayableDetail:DemoCustomerCode", refs)
        self.assertIn("客户编码", refs["schema:u8:Sample_PayableDetail:DemoCustomerCode"].terms)

    def test_empty_export_is_explicitly_incomplete_and_symlinks_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            result = read_u8_export(folder)
            self.assertFalse(result.coverage_complete)
            self.assertTrue(result.warnings)
            source = Path(folder) / "outside.html"
            try:
                source.symlink_to(FIXTURE_DIR / "table_receivables.html")
            except OSError:
                self.skipTest("symlinks unavailable")
            with self.assertRaisesRegex(U8SchemaError, "symlink"):
                read_u8_export(folder)

    def test_preserves_same_table_across_u8_versions(self):
        page = '<h1 class="dxH1">SameTable Table [VERSION]</h1><table class="columnlisttable"><tr><td class="linkcell"><strong>ID</strong></td><td class="descriptioncell">编号</td></tr></table>'
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "old.html").write_text(page.replace("VERSION", "U861"), encoding="utf-8")
            (root / "new.html").write_text(page.replace("VERSION", "U870"), encoding="utf-8")
            (root / "new-copy.html").write_text(page.replace("VERSION", "U870").replace("编号", "标识"), encoding="utf-8")
            records = read_u8_export(root).records
            refs = {record.ref_id for record in records}
            self.assertEqual(len(refs), len(records))
            self.assertIn("schema:u8:SameTable@U861", refs)
            self.assertEqual(len([ref for ref in refs if ref.startswith("schema:u8:SameTable@U870#") and ref.count(":") == 2]), 2)


if __name__ == "__main__":
    unittest.main()
