import hashlib
import tempfile
import unittest
from pathlib import Path

from report_agent.ingestion.cpt import CPTParseError, parse_cpt


FIXTURE = Path(__file__).parent / "fixtures" / "minimal_report.cpt"


class CPTIngestionTests(unittest.TestCase):
    def _parse_query(self, query):
        import xml.etree.ElementTree as ET
        root = ET.Element("WorkBook")
        node = ET.SubElement(root, "TableData", name="source")
        ET.SubElement(node, "Query").text = query
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.cpt"
            path.write_bytes(ET.tostring(root, encoding="utf-8"))
            return parse_cpt(path)

    def test_adjacent_bracket_alias_is_not_part_of_table_name(self):
        report = self._parse_query("SELECT A.ID FROM dbo.[receivables]A JOIN [customer]c ON c.ID=A.ID")
        self.assertEqual(report.datasets[0].table_refs, ("customer", "dbo.receivables"))
        self.assertEqual(report.warnings, ())

    def test_bracketed_multipart_names_and_escaped_bracket_are_preserved(self):
        report = self._parse_query("SELECT * FROM [archive db] . [dbo] . [a]]b]x")
        self.assertEqual(report.datasets[0].table_refs, ("archive db.dbo.a]b",))

    def test_alias_inside_multipart_chain_is_not_invented_as_database_name(self):
        sql = "SELECT * FROM [archive]A.dbo.customer c JOIN dbo.[receivables]r ON 1=1"
        report = self._parse_query(sql)
        self.assertEqual(report.datasets[0].query, sql)
        self.assertEqual(report.datasets[0].table_refs, ("dbo.receivables",))
        self.assertTrue(any("ambiguous multipart reference" in warning for warning in report.warnings))

    def test_omitted_schema_is_preserved_in_lexical_candidate(self):
        report = self._parse_query("SELECT * FROM archive..customer c")
        self.assertEqual(report.datasets[0].table_refs, ("archive..customer",))

    def test_quoted_alias_inside_multipart_chain_is_also_ambiguous(self):
        for ref in ('[archive][A].dbo.customer', '[archive] AS [A].dbo.customer', '[archive] AS "A".dbo.customer'):
            with self.subTest(ref=ref):
                report = self._parse_query("SELECT * FROM " + ref)
                self.assertEqual(report.datasets[0].table_refs, ())
                self.assertTrue(report.warnings)

    def test_extracts_datasets_queries_parameters_and_table_candidates(self):
        report = parse_cpt(FIXTURE)

        self.assertEqual(report.dataset_count, 2)
        self.assertEqual(report.sql_query_count, 1)
        self.assertEqual(report.datasets[0].name, "receivables")
        self.assertEqual(report.datasets[0].parameters, ("month",))
        self.assertEqual(
            report.datasets[0].table_refs,
            ("demo_legacy.dbo.customer", "demo_legacy.dbo.receivables"),
        )
        self.assertEqual(report.datasets[1].kind, "non_sql")

    def test_records_stable_sha256_and_size(self):
        report = parse_cpt(FIXTURE)
        raw = FIXTURE.read_bytes()
        self.assertEqual(report.sha256, hashlib.sha256(raw).hexdigest())
        self.assertEqual(report.byte_size, len(raw))
        self.assertEqual(report.source_name, FIXTURE.name)

    def test_extracts_business_parameter_from_fine_report_expression(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "expression.cpt"
            path.write_text(
                "<WorkBook><TableData><Query>"
                "SELECT * FROM t WHERE d &lt;= '${dates}' "
                "${if(len(cinvtype) == 0,'',\" and kind in ('\"+cinvtype+\"') \" )}"
                "</Query></TableData></WorkBook>",
                encoding="utf-8",
            )
            report = parse_cpt(path)

        self.assertEqual(report.datasets[0].parameters, ("cinvtype", "dates"))

    def test_rejects_malformed_xml(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.cpt"
            path.write_text("<WorkBook><broken>", encoding="utf-8")
            with self.assertRaises(CPTParseError):
                parse_cpt(path)

    def test_rejects_oversized_input_before_parsing(self):
        with self.assertRaises(CPTParseError):
            parse_cpt(FIXTURE, max_bytes=10)


if __name__ == "__main__":
    unittest.main()
