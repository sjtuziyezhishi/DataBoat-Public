import unittest

from report_agent.agents.codecs import REVIEW_PLAN_CODEC
from report_agent.review.models import (
    ExecutionSummary,
    ReconciliationCheck,
    ReviewPackage,
    ReviewPlan,
    ReviewProbe,
)


class ReviewModelTests(unittest.TestCase):
    def test_review_probe_schema_requires_non_empty_text(self):
        probe_schema = REVIEW_PLAN_CODEC.schema["properties"]["probes"]["items"]
        for name in ("probe_id", "claim", "sql", "comparison"):
            self.assertEqual(probe_schema["properties"][name]["minLength"], 1)

    def probe(self, probe_id="population"):
        return ReviewProbe(
            probe_id, "Count eligible rows.",
            "SELECT TOP 10 ID FROM AR_DemoBatch", ("schema:u9:table:AR_DemoBatch",),
            "compare row population", 10, 10,
        )

    def test_review_plan_requires_unique_bounded_probes(self):
        plan = ReviewPlan("m1", (self.probe(),), "u9-review")

        self.assertEqual(plan.probes[0].probe_id, "population")
        self.assertEqual(plan.to_dict()["source"], "u9-review")

        with self.assertRaisesRegex(ValueError, "unique"):
            ReviewPlan("m1", (self.probe(), self.probe()), "u9-review")

    def test_execution_summary_requires_protected_reference(self):
        with self.assertRaisesRegex(ValueError, "protected"):
            ExecutionSummary(
                "exec-1", "population", "succeeded", 1, False,
                ("count",), {"count": "1"}, "file:///rows", "a" * 64,
            )

    def test_review_package_hash_changes_with_checks(self):
        plan = ReviewPlan("m1", (self.probe(),), "u9-review")
        execution = ExecutionSummary(
            "exec-1", "population", "succeeded", 1, False,
            ("count",), {"count": "1"}, "protected://review/exec-1", "a" * 64,
        )
        passed = ReconciliationCheck(
            "population", "pass", "1", "1", "0", ("exec-1",), "Counts match."
        )
        failed = ReconciliationCheck(
            "population", "fail", "2", "1", "0", ("exec-1",), "Counts differ."
        )

        first = ReviewPackage.build("m1", "b" * 64, {}, execution, plan, (execution,), (passed,))
        second = ReviewPackage.build("m1", "b" * 64, {}, execution, plan, (execution,), (failed,))

        self.assertNotEqual(first.package_hash, second.package_hash)
        self.assertEqual(first.to_dict()["report_id"], "m1")

    def test_review_plan_codec_rejects_extra_keys(self):
        payload = {
            "report_id": "m1", "source": "u9-review",
            "probes": [{
                "probe_id": "population", "claim": "Count rows.",
                "sql": "SELECT TOP 10 ID FROM AR_DemoBatch",
                "evidence_refs": ["schema:u9:table:AR_DemoBatch"],
                "comparison": "compare population", "max_rows": 10,
                "timeout_seconds": 10,
            }],
        }

        self.assertEqual(REVIEW_PLAN_CODEC.decode(payload).source, "u9-review")
        with self.assertRaisesRegex(ValueError, "extra"):
            REVIEW_PLAN_CODEC.decode({**payload, "private_reasoning": "forbidden"})


if __name__ == "__main__":
    unittest.main()
