import unittest
from pathlib import Path

from report_agent.evidence.clues import build_report_clues, semantic_terms


FIXTURE = Path(__file__).parent / "fixtures" / "demo_manifest_minimal.json"


class EvidenceClueTests(unittest.TestCase):
    def test_builds_sanitized_terms_and_table_refs(self):
        clues = build_report_clues(FIXTURE, "迁移客户应收账龄，按到期日期统计")
        self.assertEqual(clues.report_id, "demo-receivables")
        self.assertTrue({"应收", "客户", "账龄", "日期"}.issubset(clues.terms))
        self.assertIn("demo_receivables", clues.table_terms)
        self.assertTrue({
            "dbo", "demo_legacy", "dates", "code", "select", "from", "join",
            "case", "cast", "convert", "group", "order",
        }.isdisjoint(clues.terms))
        serialized = str(clues.to_dict()).lower()
        self.assertNotIn("query_sha256", serialized)
        self.assertNotIn("bbbbbbbb", serialized)

    def test_rejects_wrong_manifest_shape(self):
        with self.assertRaisesRegex(ValueError, "manifest"):
            build_report_clues(Path(__file__), "request")

    def test_semantic_aliases_do_not_treat_custom_extension_fields_as_customers(self):
        self.assertNotIn("customer", semantic_terms("Cust4DeliveryLeadTime"))
        self.assertIn("customer", semantic_terms("AccrueCust"))
        self.assertIn("customer", semantic_terms("terminalCus"))

    def test_geography_aliases_normalize_country_and_region_slots(self):
        terms = semantic_terms("terminal customer Territory area Country Nation")

        self.assertIn("region", terms)
        self.assertIn("country", terms)


if __name__ == "__main__":
    unittest.main()
def test_inventory_slots_connect_legacy_terms_without_claiming_physical_mapping():
    from report_agent.evidence.clues import semantic_terms
    assert 'inventory' in semantic_terms('库存','demo_Inventory_Stock')
    assert 'item' in semantic_terms('cInvCode','物料')
    assert 'warehouse' in semantic_terms('cWhCode','仓库')
    assert 'cost' in semantic_terms('iCost2','成本')
