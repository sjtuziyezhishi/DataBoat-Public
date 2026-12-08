import json
import unittest

from report_agent.domain.artifacts import (
    ExecutionRecord,
    HumanDecision,
    IdentifierHypothesis,
    ModelUsage,
    QueryPlan,
    ReportSpec,
    ReviewEvidence,
    SQLCandidate,
)


class ArtifactTests(unittest.TestCase):
    def test_query_plan_serializes_typed_identifier_hypotheses(self):
        table = IdentifierHypothesis(
            "table", "AR_DemoBatch", ("schema:u9:UFIDA.U9.AR.DemoBatch",),
            "dimension", "medium", "Closest frozen receivables batch entity.",
            "A wrong table would change the report population.",
        )
        column = IdentifierHypothesis(
            "column", "AR_DemoBatch.Customer_ID",
            ("schema:u9:UFIDA.U9.Sample.Customer",), "join_key", "medium",
            "Customer entity is the closest frozen semantic match.",
            "A wrong key can duplicate or omit receivable rows.",
        )

        plan = QueryPlan(
            "r1", ("draft",), identifier_hypotheses=(table, column)
        )

        payload = plan.to_dict()
        self.assertEqual(
            payload["identifier_hypotheses"][1]["physical_identifier"],
            "AR_DemoBatch.Customer_ID",
        )
        json.dumps(payload)

    def test_identifier_hypothesis_rejects_invalid_enums(self):
        base = {
            "identifier_kind": "column",
            "physical_identifier": "AR_DemoBatch.Customer_ID",
            "evidence_refs": ("schema:u9:logical:customer",),
            "role": "join_key",
            "confidence": "medium",
            "rationale": "Closest available semantic match.",
            "failure_impact": "Rows may be joined to the wrong customer.",
        }
        for field, value in (
            ("identifier_kind", "database"),
            ("role", "owner"),
            ("confidence", "certain"),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                IdentifierHypothesis(**{**base, field: value})

    def test_identifier_hypothesis_requires_auditable_content(self):
        base = {
            "identifier_kind": "column",
            "physical_identifier": "AR_DemoBatch.Customer_ID",
            "evidence_refs": ("schema:u9:logical:customer",),
            "role": "join_key",
            "confidence": "medium",
            "rationale": "Closest available semantic match.",
            "failure_impact": "Rows may be joined to the wrong customer.",
        }
        for field, value in (
            ("physical_identifier", ""),
            ("evidence_refs", ()),
            ("rationale", ""),
            ("failure_impact", ""),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                IdentifierHypothesis(**{**base, field: value})

    def test_column_hypothesis_requires_table_qualified_target(self):
        with self.assertRaisesRegex(ValueError, "table-qualified"):
            IdentifierHypothesis(
                "column", "Customer_ID", ("schema:u9:logical:customer",),
                "join_key", "low", "Closest available match.",
                "Rows may be joined incorrectly.",
            )

    def test_report_spec_is_immutable_and_json_safe(self):
        spec = ReportSpec(report_id="r1", source_mode="migration", target_system="U9")
        self.assertEqual(spec.to_dict()["report_id"], "r1")
        with self.assertRaises(Exception):
            spec.report_id = "changed"

    def test_report_spec_requires_identity_and_target(self):
        with self.assertRaises(ValueError):
            ReportSpec(report_id="", source_mode="migration", target_system="U9")
        with self.assertRaises(ValueError):
            ReportSpec(report_id="r1", source_mode="migration", target_system="")

    def test_all_artifacts_are_json_safe(self):
        artifacts = [
            QueryPlan(report_id="r1", steps=("locate schema", "draft SQL")),
            SQLCandidate(report_id="r1", sql="SELECT id FROM orders LIMIT 10"),
            ExecutionRecord(
                report_id="r1",
                execution_id="exec-1",
                source="U9",
                status="succeeded",
                result_ref="protected://result/exec-1",
            ),
            ReviewEvidence(
                report_id="r1",
                verdict="pass",
                checks=("sql_safety", "sample_consistency"),
            ),
            HumanDecision(report_id="r1", decision="approved", reviewer_id="reviewer-1"),
        ]
        for artifact in artifacts:
            payload = artifact.to_dict()
            self.assertEqual(payload["report_id"], "r1")
            self.assertEqual(payload["version"], 1)
            json.dumps(payload)

    def test_artifacts_require_report_identity(self):
        constructors = [
            lambda: QueryPlan(report_id="", steps=("draft",)),
            lambda: SQLCandidate(report_id="", sql="SELECT 1"),
            lambda: ExecutionRecord(
                report_id="", execution_id="exec-1", source="U9", status="succeeded"
            ),
            lambda: ReviewEvidence(report_id="", verdict="pass"),
            lambda: HumanDecision(report_id="", decision="rejected", reviewer_id="reviewer-1"),
        ]
        for construct in constructors:
            with self.assertRaises(ValueError):
                construct()

    def test_usage_rejects_negative_token_counts(self):
        with self.assertRaises(ValueError):
            ModelUsage(stage="worker", input_tokens=-1, output_tokens=0)

    def test_approved_decision_requires_reviewer(self):
        with self.assertRaises(ValueError):
            HumanDecision(report_id="r1", decision="approved", reviewer_id="")

    def test_artifacts_exclude_raw_results_and_credentials(self):
        field_names = {
            field
            for artifact in (
                ReportSpec,
                QueryPlan,
                SQLCandidate,
                ExecutionRecord,
                ReviewEvidence,
                HumanDecision,
            )
            for field in artifact.__dataclass_fields__
        }
        self.assertTrue({"password", "credential", "raw_results"}.isdisjoint(field_names))


if __name__ == "__main__":
    unittest.main()
