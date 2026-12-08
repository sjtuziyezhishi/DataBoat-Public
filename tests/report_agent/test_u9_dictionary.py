import tempfile
import unittest
from pathlib import Path

from report_agent.evidence.u9_dictionary import U9DictionaryError, read_u9_dictionary


FIXTURE = Path(__file__).parent / "fixtures" / "u9_dictionary_minimal.json"


class U9DictionaryTests(unittest.TestCase):
    def test_streams_entities_attributes_and_relations(self):
        result = read_u9_dictionary(FIXTURE, chunk_chars=31)
        refs = {record.ref_id: record for record in result.records}
        self.assertEqual(len(refs), 7)
        receivable = refs["schema:u9:UFIDA.U9.AR.DemoReceivable"]
        self.assertIn("应收单", receivable.terms)
        self.assertIn("customer", receivable.terms)
        self.assertIn("date", receivable.terms)
        self.assertIn("schema:u9:table:AR_DemoReceivable", receivable.relation_refs)
        physical_table = refs["schema:u9:table:AR_DemoReceivable"]
        self.assertEqual(physical_table.name, "AR_DemoReceivable")
        self.assertIn("customer", physical_table.terms)
        self.assertIn("date", physical_table.terms)
        self.assertIn("schema:u9:column:AR_DemoReceivable.Customer_ID", physical_table.relation_refs)
        self.assertIn(
            "schema:u9:UFIDA.U9.AR.DemoReceivable:DueDate", physical_table.relation_refs
        )
        customer_field = refs["schema:u9:UFIDA.U9.AR.DemoReceivable:Customer"]
        self.assertEqual(
            customer_field.relation_refs,
            (
                "schema:u9:UFIDA.U9.Sample.Customer",
                "schema:u9:column:AR_DemoReceivable.Customer_ID",
                "schema:u9:table:AR_DemoReceivable",
            ),
        )
        physical_column = refs["schema:u9:column:AR_DemoReceivable.Customer_ID"]
        self.assertEqual(physical_column.parent_ref, "schema:u9:table:AR_DemoReceivable")
        self.assertNotIn("schema:u9:column:AR_DemoReceivable.DueDate", refs)
        self.assertEqual(len(result.source_hash), 64)
        self.assertFalse(any("StatusEnum" in ref for ref in refs))

    def test_rejects_non_array_truncated_and_oversized_object(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bad.json"
            path.write_text('{"IsEntity":true}', encoding="utf-8")
            with self.assertRaisesRegex(U9DictionaryError, "top-level array"):
                read_u9_dictionary(path)
            path.write_text('[{"IsEntity":true}', encoding="utf-8")
            with self.assertRaisesRegex(U9DictionaryError, "malformed"):
                read_u9_dictionary(path)
            path.write_text('[{"IsEntity":true,"FullName":"' + "x" * 200 + '"}]', encoding="utf-8")
            with self.assertRaisesRegex(U9DictionaryError, "object limit"):
                read_u9_dictionary(path, max_object_chars=50)


if __name__ == "__main__":
    unittest.main()
