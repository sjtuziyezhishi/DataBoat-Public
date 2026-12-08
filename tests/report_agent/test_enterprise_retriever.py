import json
import tempfile
import unittest
from pathlib import Path

from report_agent.evidence.clues import ReportClues, build_report_clues
from report_agent.evidence.index import EvidenceRecord, NormalizedEvidenceIndex
from report_agent.evidence.retriever import EnterpriseEvidenceRetriever


MANIFEST = Path(__file__).parent / "fixtures" / "demo_manifest_minimal.json"


class EnterpriseRetrieverTests(unittest.TestCase):
    def setUp(self):
        source_hash = "a" * 64
        records = (
            EvidenceRecord("schema:u9:AR", "u9", "Receivable", "应收单", "", ("应收", "receivable"), ("schema:u9:Customer",), source_hash),
            EvidenceRecord("schema:u9:Customer", "u9", "Customer", "客户", "", ("客户", "customer"), (), source_hash),
            EvidenceRecord("schema:u9:DueDate", "u9", "DueDate", "到期日期", "schema:u9:AR", ("到期", "日期"), (), source_hash),
            EvidenceRecord("schema:u9:MO", "u9", "ManufacturingOrder", "生产订单", "", ("生产",), (), source_hash),
        )
        self.index = NormalizedEvidenceIndex(1, records, {"u9": source_hash}, {"neighbors": 1})

    def test_retrieves_stable_relevant_candidates_with_extras(self):
        retriever = EnterpriseEvidenceRetriever(
            self.index, {"demo-receivables": MANIFEST}, retrieval_budget=6,
            mapping_refs=("mapping:approved",), skill_refs=("skill:ar",),
            probe_refs=("probe:overlap",),
        )
        first = retriever.retrieve("demo-receivables", "客户应收账龄和到期日期")
        second = retriever.retrieve("demo-receivables", "客户应收账龄和到期日期")
        self.assertEqual(first.snapshot_hash, second.snapshot_hash)
        self.assertIn("schema:u9:AR", first.schema_refs)
        self.assertIn("schema:u9:Customer", first.schema_refs)
        self.assertIn("schema:u9:DueDate", first.schema_refs)
        self.assertNotIn("schema:u9:MO", first.schema_refs)
        self.assertEqual(first.mapping_refs, ("mapping:approved",))
        self.assertEqual(len(first.schema_refs + first.mapping_refs + first.skill_refs + first.probe_refs), 6)

    def test_fails_closed_for_unknown_empty_or_too_small_budget(self):
        with self.assertRaisesRegex(ValueError, "mandatory"):
            EnterpriseEvidenceRetriever(
                self.index, {"demo-receivables": MANIFEST}, retrieval_budget=2,
                mapping_refs=("mapping:1",), skill_refs=("skill:1",), probe_refs=("probe:1",),
            )
        retriever = EnterpriseEvidenceRetriever(self.index, {"demo-receivables": MANIFEST}, retrieval_budget=3)
        with self.assertRaisesRegex(ValueError, "unknown report"):
            retriever.retrieve("missing", "request")
        with tempfile.TemporaryDirectory() as folder:
            manifest = Path(folder) / "empty.json"
            manifest.write_text(json.dumps({
                "manifest_version": 1, "report_id": "empty",
                "source_sha256": "c" * 64, "datasets": [],
            }), encoding="utf-8")
            empty = EnterpriseEvidenceRetriever(
                self.index, {"empty": manifest}, retrieval_budget=3
            )
            with self.assertRaisesRegex(ValueError, "no matching"):
                empty.retrieve("empty", "完全无关词")

    def test_serialized_contract_does_not_contain_sensitive_payloads(self):
        result = EnterpriseEvidenceRetriever(
            self.index, {"demo-receivables": MANIFEST}, retrieval_budget=3
        ).retrieve("demo-receivables", "客户应收到期日期")
        serialized = json.dumps(result.to_dict()).lower()
        for forbidden in ("password", "credential", "select ", "raw_rows"):
            self.assertNotIn(forbidden, serialized)

    def test_limits_repeated_field_names_and_prioritizes_entities(self):
        source_hash = "a" * 64
        records = [
            EvidenceRecord("schema:u9:AR", "u9", "Receivable", "应收单", "", ("应收",), (), source_hash),
            EvidenceRecord("schema:u9:Due", "u9", "DueDate", "到期日期", "", ("到期", "日期"), (), source_hash),
        ]
        records.extend(
            EvidenceRecord(f"schema:u9:P{i}:Customer", "u9", "Customer", "客户", f"schema:u9:P{i}", ("客户", "customer"), (), source_hash)
            for i in range(8)
        )
        index = NormalizedEvidenceIndex(1, tuple(records), {"u9": source_hash}, {})
        result = EnterpriseEvidenceRetriever(
            index, {"demo-receivables": MANIFEST}, retrieval_budget=5, repeated_name_cap=2
        ).retrieve("demo-receivables", "客户应收到期日期")
        self.assertIn("schema:u9:AR", result.schema_refs)
        self.assertIn("schema:u9:Due", result.schema_refs)
        self.assertLessEqual(sum(ref.endswith(":Customer") for ref in result.schema_refs), 2)

    def test_reserves_four_fifths_of_large_budget_for_entity_families(self):
        source_hash = "a" * 64
        records = tuple(
            EvidenceRecord(
                f"schema:u9:table:AR_T{i}", "u9", f"AR_T{i}", "应收", "",
                ("应收", "customer", "money"), (), source_hash,
            )
            for i in range(8)
        ) + tuple(
            EvidenceRecord(
                f"schema:u9:field:{i}", "u9", f"Field{i}", "客户", "parent",
                ("客户", "customer"), (), source_hash,
            )
            for i in range(6)
        )
        index = NormalizedEvidenceIndex(1, records, {"u9": source_hash}, {})
        result = EnterpriseEvidenceRetriever(
            index, {"demo-receivables": MANIFEST}, retrieval_budget=10
        ).retrieve("demo-receivables", "客户应收金额")
        entity_count = sum(ref.startswith("schema:u9:table:") for ref in result.schema_refs)
        self.assertGreaterEqual(entity_count, 8)

    def test_prioritizes_physical_u9_identifiers_over_logical_class_paths(self):
        source_hash = "a" * 64
        records = (
            EvidenceRecord(
                "schema:u9:UFIDA.U9.AR.DemoReceivable", "u9",
                "UFIDA.U9.AR.DemoReceivable", "应收单", "",
                ("应收", "receivable"), ("schema:u9:table:AR_DemoReceivable",), source_hash,
            ),
            EvidenceRecord(
                "schema:u9:table:AR_DemoReceivable", "u9", "AR_DemoReceivable", "应收单物理表", "",
                ("应收", "receivable", "AR_DemoReceivable"),
                ("schema:u9:column:AR_DemoReceivable.Customer_ID",), source_hash,
            ),
            EvidenceRecord(
                "schema:u9:column:AR_DemoReceivable.Customer_ID", "u9", "Customer_ID", "客户物理列",
                "schema:u9:table:AR_DemoReceivable", ("客户", "customer", "Customer_ID"), (), source_hash,
            ),
        )
        index = NormalizedEvidenceIndex(1, records, {"u9": source_hash}, {})
        result = EnterpriseEvidenceRetriever(
            index, {"demo-receivables": MANIFEST}, retrieval_budget=3
        ).retrieve("demo-receivables", "客户应收")
        self.assertEqual(result.schema_refs[0], "schema:u9:table:AR_DemoReceivable")
        self.assertIn("schema:u9:column:AR_DemoReceivable.Customer_ID", result.schema_refs)

    def test_does_not_expand_irrelevant_custom_columns_from_matching_table(self):
        source_hash = "a" * 64
        records = (
            EvidenceRecord(
                "schema:u9:table:Demo_Customer", "u9", "Demo_Customer", "客户", "",
                ("客户", "customer"),
                (
                    "schema:u9:column:Demo_Customer.Code",
                    "schema:u9:column:Demo_Customer.Cust4DeliveryLeadTime",
                ), source_hash,
            ),
            EvidenceRecord(
                "schema:u9:column:Demo_Customer.Code", "u9", "Code", "客户编码",
                "schema:u9:table:Demo_Customer", ("客户", "customer", "code"), (), source_hash,
            ),
            EvidenceRecord(
                "schema:u9:column:Demo_Customer.Cust4DeliveryLeadTime", "u9",
                "Cust4DeliveryLeadTime", "transit lead time",
                "schema:u9:table:Demo_Customer", ("transit", "lead", "time"), (), source_hash,
            ),
        )
        index = NormalizedEvidenceIndex(1, records, {"u9": source_hash}, {})
        result = EnterpriseEvidenceRetriever(
            index, {"demo-receivables": MANIFEST}, retrieval_budget=3
        ).retrieve("demo-receivables", "客户应收")
        self.assertIn("schema:u9:column:Demo_Customer.Code", result.schema_refs)
        self.assertNotIn(
            "schema:u9:column:Demo_Customer.Cust4DeliveryLeadTime", result.schema_refs
        )

    def test_expands_only_semantically_matching_logical_attributes(self):
        source_hash = "a" * 64
        records = (
            EvidenceRecord(
                "schema:u9:table:AR_Bill", "u9", "AR_Bill", "应收单", "",
                ("应收", "money"),
                ("schema:u9:logical:AR_Bill:Maturity", "schema:u9:logical:AR_Bill:Memo"),
                source_hash,
            ),
            EvidenceRecord(
                "schema:u9:logical:AR_Bill:Maturity", "u9", "Maturity", "到期日", "entity",
                ("aging", "date"), (), source_hash,
            ),
            EvidenceRecord(
                "schema:u9:logical:AR_Bill:Memo", "u9", "Memo", "备注", "entity",
                ("memo",), (), source_hash,
            ),
        )
        index = NormalizedEvidenceIndex(1, records, {"u9": source_hash}, {})
        result = EnterpriseEvidenceRetriever(
            index, {"demo-receivables": MANIFEST}, retrieval_budget=3
        ).retrieve("demo-receivables", "应收账龄到期日金额")
        self.assertIn("schema:u9:logical:AR_Bill:Maturity", result.schema_refs)
        self.assertNotIn("schema:u9:logical:AR_Bill:Memo", result.schema_refs)

    def test_weak_sql_substrings_do_not_receive_physical_identifier_bonus(self):
        source_hash = "a" * 64
        weak = EvidenceRecord(
            "schema:u9:table:Sample_ShiftCalendar", "u9",
            "Sample_ShiftCalendar", "calendar", "", ("calendar",), (), source_hash,
        )
        strong = EvidenceRecord(
            "schema:u9:table:AR_DemoReceivable", "u9", "AR_DemoReceivable", "应收",
            "", ("receivables",), (), source_hash,
        )
        index = NormalizedEvidenceIndex(1, (weak, strong), {"u9": source_hash}, {})
        result = EnterpriseEvidenceRetriever(
            index, {"demo-receivables": MANIFEST}, retrieval_budget=2
        ).retrieve("demo-receivables", "receivables day")
        self.assertEqual(result.schema_refs[0], "schema:u9:table:AR_DemoReceivable")

    def test_receivable_domain_ranks_above_generic_cross_domain_slot_overlap(self):
        source_hash = "a" * 64
        ar = EvidenceRecord(
            "schema:u9:table:AR_DemoInstallment", "u9", "AR_DemoInstallment", "应收分期", "",
            ("应收", "aging", "balance", "money"), (), source_hash,
        )
        generic = EvidenceRecord(
            "schema:u9:table:Demo_Order", "u9", "Demo_Order", "sales order", "",
            ("customer", "date", "currency", "money", "balance", "rate", "status"),
            (), source_hash,
        )
        index = NormalizedEvidenceIndex(1, (ar, generic), {"u9": source_hash}, {})
        result = EnterpriseEvidenceRetriever(
            index, {"demo-receivables": MANIFEST}, retrieval_budget=2
        ).retrieve("demo-receivables", "应收账龄客户日期币种金额余额汇率状态")
        clues = build_report_clues(
            MANIFEST, "应收账龄客户日期币种金额余额汇率状态"
        )
        retriever = EnterpriseEvidenceRetriever(
            index, {"demo-receivables": MANIFEST}, retrieval_budget=2
        )
        self.assertGreater(retriever._score(ar, clues), retriever._score(generic, clues))
        self.assertEqual(result.schema_refs[0], ar.ref_id)

    def test_weak_logical_relation_does_not_boost_physical_table(self):
        source_hash = "a" * 64
        logical = EvidenceRecord(
            "schema:u9:logical:WorkCalendarDayShift", "u9",
            "WorkCalendarDayShift", "calendar", "", ("calendar",),
            ("schema:u9:table:Sample_Calendar",), source_hash,
        )
        physical = EvidenceRecord(
            "schema:u9:table:Sample_Calendar", "u9", "Sample_Calendar", "calendar",
            "", ("calendar",), ("schema:u9:logical:WorkCalendarDayShift",), source_hash,
        )
        index = NormalizedEvidenceIndex(1, (logical, physical), {"u9": source_hash}, {})
        retriever = EnterpriseEvidenceRetriever(
            index, {"demo-receivables": MANIFEST}, retrieval_budget=2
        )
        clues = ReportClues("demo-receivables", "manifest", "source", ("day",), ())
        self.assertFalse(retriever._has_strong_semantic_match(logical, clues))
        result = retriever._rank("demo-receivables", clues)
        self.assertEqual(result.schema_refs[0], logical.ref_id)

    def test_deduplicates_logical_entity_and_its_physical_table_family(self):
        source_hash = "a" * 64
        records = (
            EvidenceRecord(
                "schema:u9:logical:Bill", "u9", "Bill", "应收单", "",
                ("应收", "customer", "money"), ("schema:u9:table:AR_Bill",), source_hash,
            ),
            EvidenceRecord(
                "schema:u9:table:AR_Bill", "u9", "AR_Bill", "应收单", "",
                ("应收", "customer", "money"), ("schema:u9:logical:Bill",), source_hash,
            ),
            EvidenceRecord(
                "schema:u9:table:AR_DemoInstallment", "u9", "AR_DemoInstallment", "应收分期", "",
                ("应收", "aging", "balance"), (), source_hash,
            ),
        )
        index = NormalizedEvidenceIndex(1, records, {"u9": source_hash}, {})
        result = EnterpriseEvidenceRetriever(
            index, {"demo-receivables": MANIFEST}, retrieval_budget=2
        ).retrieve("demo-receivables", "应收客户金额账龄余额")
        self.assertEqual(len(result.schema_refs), 2)
        self.assertIn("schema:u9:table:AR_Bill", result.schema_refs)
        self.assertIn("schema:u9:table:AR_DemoInstallment", result.schema_refs)

    def test_entity_cap_is_applied_after_family_deduplication(self):
        source_hash = "a" * 64
        records = []
        for i in range(8):
            table_ref = f"schema:u9:table:AR_T{i}"
            logical_ref = f"schema:u9:logical:T{i}"
            records.extend((
                EvidenceRecord(
                    table_ref, "u9", f"AR_T{i}", "应收", "",
                    ("应收", "money"), (logical_ref,), source_hash,
                ),
                EvidenceRecord(
                    logical_ref, "u9", f"T{i}", "应收", "",
                    ("应收", "money"), (table_ref,), source_hash,
                ),
            ))
        index = NormalizedEvidenceIndex(1, tuple(records), {"u9": source_hash}, {})
        result = EnterpriseEvidenceRetriever(
            index, {"demo-receivables": MANIFEST}, retrieval_budget=10
        ).retrieve("demo-receivables", "应收金额")
        self.assertEqual(len(result.schema_refs), 8)
        self.assertTrue(all(ref.startswith("schema:u9:table:") for ref in result.schema_refs))

    def test_private_u8_identifiers_expand_into_cross_schema_semantic_slots(self):
        from types import SimpleNamespace

        source_hash = "a" * 64
        records = (
            EvidenceRecord(
                "schema:u9:table:AR_DemoBatch", "u9", "AR_DemoBatch",
                "receivable batch", "", ("receivable", "currency", "money"), (), source_hash,
            ),
            EvidenceRecord(
                "schema:u9:table:AR_DemoLine", "u9", "AR_DemoLine",
                "receivable line", "",
                ("receivable", "customer", "date", "currency", "money", "balance", "aging"),
                (), source_hash,
            ),
        )
        index = NormalizedEvidenceIndex(1, records, {"u9": source_hash}, {})
        dataset = SimpleNamespace(
            kind="sql", source_sql=(
                "SELECT terminalCus, ddDate, sail, cexchName, "
                "outstandingAmount, outstandingAmount * dnflat FROM receivables"
            ),
            name="receivables", parameters=(), table_refs=("dbo.receivables",),
            dataset_id="dataset-001", sql_sha256="b" * 64,
        )
        result = EnterpriseEvidenceRetriever(
            index, {"demo-receivables": MANIFEST}, retrieval_budget=2
        ).retrieve_dataset("demo-receivables", dataset)
        self.assertEqual(result.schema_refs[0], "schema:u9:table:AR_DemoLine")

    def test_priority_slots_prefer_relationship_path_over_unrelated_name_match(self):
        source_hash = "a" * 64
        records = (
            EvidenceRecord(
                "schema:u9:table:Demo_Customer", "u9", "Demo_Customer", "客户", "",
                ("客户", "customer"),
                ("schema:u9:logical:Customer",), source_hash,
            ),
            EvidenceRecord(
                "schema:u9:logical:Customer", "u9", "Customer", "客户", "",
                ("客户", "customer"),
                ("schema:u9:table:Demo_Customer", "schema:u9:logical:Customer:Territory"),
                source_hash,
            ),
            EvidenceRecord(
                "schema:u9:logical:Customer:Territory", "u9", "Territory", "客户区域",
                "schema:u9:logical:Customer", ("Territory",),
                ("schema:u9:logical:Territory", "schema:u9:table:Demo_Customer"),
                source_hash,
            ),
            EvidenceRecord(
                "schema:u9:logical:Territory", "u9", "Territory", "区域", "",
                ("Territory",),
                ("schema:u9:table:Sample_Territory", "schema:u9:logical:Territory:Country"),
                source_hash,
            ),
            EvidenceRecord(
                "schema:u9:table:Sample_Territory", "u9", "Sample_Territory", "区域", "",
                ("Territory",), ("schema:u9:logical:Territory",),
                source_hash,
            ),
            EvidenceRecord(
                "schema:u9:logical:Territory:Country", "u9", "Country", "国家",
                "schema:u9:logical:Territory", ("Country",),
                ("schema:u9:logical:Country", "schema:u9:table:Sample_Territory"),
                source_hash,
            ),
            EvidenceRecord(
                "schema:u9:logical:Country", "u9", "Country", "国家", "",
                ("Country",), ("schema:u9:table:Sample_Country",), source_hash,
            ),
            EvidenceRecord(
                "schema:u9:table:Sample_Country", "u9", "Sample_Country", "国家", "",
                ("Country",), ("schema:u9:logical:Country",), source_hash,
            ),
            EvidenceRecord(
                "schema:u9:table:A_PlanningRegion", "u9", "A_PlanningRegion", "规划区域", "",
                ("区域", "region"), (), source_hash,
            ),
            EvidenceRecord(
                "schema:u9:table:AR_Bill", "u9", "AR_Bill", "应收", "",
                ("应收", "receivable"), (), source_hash,
            ),
        )
        index = NormalizedEvidenceIndex(1, records, {"u9": source_hash}, {})

        result = EnterpriseEvidenceRetriever(
            index, {"demo-receivables": MANIFEST}, retrieval_budget=6
        ).retrieve("demo-receivables", "客户应收 country region")

        self.assertIn("schema:u9:logical:Customer:Territory", result.schema_refs)
        self.assertIn("schema:u9:logical:Territory:Country", result.schema_refs)
        self.assertNotIn("schema:u9:table:A_PlanningRegion", result.schema_refs)

    def test_target_schema_candidates_never_include_u8_records(self):
        source_hash = "a" * 64
        index = NormalizedEvidenceIndex(1, (
            EvidenceRecord(
                "schema:u8:LegacyAR", "u8", "LegacyAR", "应收客户账龄金额", "",
                ("应收", "客户", "账龄", "金额", "receivables", "customer"),
                (), source_hash,
            ),
            EvidenceRecord(
                "schema:u9:table:AR_Bill", "u9", "AR_Bill", "应收", "",
                ("应收", "receivables"), (), source_hash,
            ),
        ), {"u8": source_hash, "u9": source_hash}, {})

        result = EnterpriseEvidenceRetriever(
            index, {"demo-receivables": MANIFEST}, retrieval_budget=2
        ).retrieve("demo-receivables", "客户应收账龄金额")

        self.assertEqual(result.schema_refs, ("schema:u9:table:AR_Bill",))


if __name__ == "__main__":
    unittest.main()
