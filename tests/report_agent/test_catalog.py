import unittest

from report_agent.catalog.models import MappingEvidence, SchemaGraph, SchemaSnapshot
from report_agent.catalog.service import SchemaCatalog


class CatalogTests(unittest.TestCase):
    def test_schema_hash_is_deterministic_and_source_specific(self):
        first = SchemaSnapshot("U9", "v1", {"orders": {"id": "int", "amount": "decimal"}}, ())
        reordered = SchemaSnapshot("U9", "v1", {"orders": {"amount": "decimal", "id": "int"}}, ())
        other = SchemaSnapshot("U8", "v1", first.entities, ())
        self.assertEqual(first.schema_hash, reordered.schema_hash)
        self.assertNotEqual(first.schema_hash, other.schema_hash)

    def test_lookup_entities_fields_and_relations_without_cross_source_leakage(self):
        catalog = SchemaCatalog()
        catalog.add_snapshot(
            SchemaSnapshot(
                "U9", "v1", {"orders": {"id": "int", "customer_id": "int"}},
                (("orders.customer_id", "customers.id"),),
            )
        )
        self.assertEqual(catalog.fields("U9", "v1", "orders"), {"id": "int", "customer_id": "int"})
        self.assertEqual(catalog.relations("U9", "v1", "orders"), (("orders.customer_id", "customers.id"),))
        with self.assertRaises(KeyError):
            catalog.fields("U8", "v1", "orders")

    def test_mapping_preserves_kind_conditions_provenance_and_candidates(self):
        mapping = MappingEvidence(
            mapping_id="m1", source_ref="U8.orders.code", target_refs=("U9.items.code", "U9.orders.item_code"),
            kind="contextual", conditions=("document_type=purchase",), provenance_refs=("sample:company-1",),
            confidence=0.7,
        )
        self.assertEqual(len(mapping.target_refs), 2)
        self.assertEqual(mapping.conditions, ("document_type=purchase",))

    def test_confidence_range_and_approval_evidence(self):
        with self.assertRaises(ValueError):
            MappingEvidence("m1", "a", ("b",), "exact", (), ("sample:1",), 1.1)
        with self.assertRaises(ValueError):
            MappingEvidence("m2", "a", ("b",), "inferred", (), ("model:1",), 0.5, human_approved=True)

    def test_schema_graph_keeps_entities_fields_and_relations_in_one_snapshot(self):
        snapshot = SchemaSnapshot(
            "U9",
            "v1",
            {
                "orders": {"id": "int", "customer_id": "int"},
                "customers": {"id": "int"},
            },
            (("orders.customer_id", "customers.id"),),
        )
        graph = SchemaGraph(snapshot)
        self.assertEqual(graph.entities(), ("customers", "orders"))
        self.assertEqual(graph.fields("orders"), {"id": "int", "customer_id": "int"})
        self.assertEqual(graph.neighbors("orders"), ("customers",))
        self.assertEqual(graph.datasource, "U9")
        self.assertEqual(graph.schema_hash, snapshot.schema_hash)


if __name__ == "__main__":
    unittest.main()
