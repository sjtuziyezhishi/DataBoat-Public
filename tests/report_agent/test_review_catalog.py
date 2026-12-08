import copy
import unittest

from report_agent.review.catalog import build_review_catalog, review_catalog_refs


def schema_snapshot():
    return {
        "format": "evoquery.live-schema-evidence.v1", "collected_at": "2026-10-27T01:00:00Z",
        "source_catalog_hash": "a" * 64, "table_count": 1, "column_count": 1,
        "generation_plan": "GENERATION_ONLY_MARKER",
        "tables": [{
            "schema_name": "dbo", "table_name": "T", "verified_in_database": True,
            "ref_id": "schema:u9:table:dbo.T", "physical_identifier": "dbo.T",
            "columns": [{
                "column_name": "Amount", "data_type": "decimal", "is_nullable": True,
                "ref_id": "schema:u9:column:dbo.T.Amount", "verified_in_database": True,
                "physical_identifier": "dbo.T.Amount",
                "dictionary_annotations": ["GENERATION_ONLY_MARKER"],
            }],
        }],
    }


class ReviewCatalogTests(unittest.TestCase):
    def test_only_verified_physical_schema_crosses_review_boundary(self):
        snapshot = schema_snapshot()
        original = copy.deepcopy(snapshot)
        catalog = build_review_catalog(snapshot)
        self.assertNotIn("GENERATION_ONLY_MARKER", str(catalog))
        self.assertEqual(snapshot, original)
        self.assertEqual(set(review_catalog_refs(catalog)), {
            "schema:u9:table:dbo.T", "schema:u9:column:dbo.T.Amount",
        })

    def test_rejects_unverified_or_incomplete_schema(self):
        for key, value in (("column_count", 2), ("table_count", 2)):
            snapshot = schema_snapshot()
            snapshot[key] = value
            with self.assertRaises(ValueError):
                build_review_catalog(snapshot)
        snapshot = schema_snapshot()
        snapshot["tables"][0]["columns"][0]["verified_in_database"] = False
        with self.assertRaises(ValueError):
            build_review_catalog(snapshot)

    def test_hash_and_record_allowlist_reject_tampered_catalog(self):
        catalog = build_review_catalog(schema_snapshot())
        catalog["records"][0]["generation_notes"] = "GENERATION_ONLY_MARKER"
        with self.assertRaises(ValueError):
            review_catalog_refs(catalog)

    def test_generation_query_plan_is_not_a_review_catalog(self):
        with self.assertRaises(ValueError):
            review_catalog_refs({"report_id": "m1", "schema_refs": ["schema:u9:table:T"]})
