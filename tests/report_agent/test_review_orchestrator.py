import unittest
from dataclasses import replace

from report_agent.review.models import (
    ExecutionSummary,
    ReconciliationCheck,
    ReviewPackage,
    ReviewPlan,
    ReviewProbe,
)
from report_agent.review.orchestrator import ReviewWorkflow, ReviewWorkflowError


def package(*, candidate_hash="candidate-1", check_status="pass"):
    candidate = ExecutionSummary(
        "candidate-exec", "candidate", "succeeded", 1, False,
        ("total",), {"total": "10"}, "protected://candidate", candidate_hash,
    )
    probe = ReviewProbe(
        "total-probe", "independent total", "SELECT TOP (1) 10 AS total",
        ("schema:u9:table:T",), "decimal", 1, 5,
    )
    plan = ReviewPlan("m1", (probe,), "u9-review")
    probe_exec = ExecutionSummary(
        "probe-exec", "total-probe", "succeeded", 1, False,
        ("total",), {"total": "10"}, "protected://probe", "probe-hash",
    )
    check = ReconciliationCheck(
        "total", check_status, "10", "10", "0", ("candidate-exec", "probe-exec"),
        "deterministic comparison",
    )
    return ReviewPackage.build(
        "m1", candidate_hash, {"physical_tables": ["T"]}, candidate,
        plan, (probe_exec,), (check,),
    )


class ReviewWorkflowTests(unittest.TestCase):
    def test_only_full_two_gate_sequence_can_complete(self):
        workflow = ReviewWorkflow("m1")
        self.assertEqual(workflow.state, "generated")
        workflow.mark_structurally_valid()
        workflow.mark_candidate_executed()
        workflow.submit_review_package(package(), review_agent_verdict="pass")
        self.assertEqual(workflow.state, "awaiting_human")
        workflow.record_human_decision(
            package_hash=workflow.active_package_hash,
            decision="approved",
            reviewer_id="authorized-reviewer",
        )
        self.assertEqual(workflow.state, "completed")

    def test_review_agent_cannot_override_deterministic_failure(self):
        workflow = ReviewWorkflow("m1")
        workflow.mark_structurally_valid()
        workflow.mark_candidate_executed()
        workflow.submit_review_package(
            package(check_status="fail"), review_agent_verdict="pass"
        )
        self.assertEqual(workflow.state, "independently_reviewed")
        with self.assertRaises(ReviewWorkflowError):
            workflow.record_human_decision(
                package_hash=workflow.active_package_hash,
                decision="approved",
                reviewer_id="authorized-reviewer",
            )

    def test_stale_package_approval_is_rejected(self):
        workflow = ReviewWorkflow("m1")
        workflow.mark_structurally_valid()
        workflow.mark_candidate_executed()
        old = package()
        workflow.submit_review_package(old, review_agent_verdict="pass")
        new = package(candidate_hash="candidate-2")
        workflow.submit_review_package(new, review_agent_verdict="pass")
        with self.assertRaises(ReviewWorkflowError):
            workflow.record_human_decision(
                package_hash=old.package_hash,
                decision="approved",
                reviewer_id="authorized-reviewer",
            )
        self.assertEqual(workflow.state, "awaiting_human")

    def test_incomplete_execution_receipts_cannot_open_human_gate(self):
        original = package()
        variants = {
            "candidate_failed": replace(original, candidate_execution=replace(original.candidate_execution, status="failed")),
            "candidate_truncated": replace(original, candidate_execution=replace(original.candidate_execution, truncated=True)),
            "probe_failed": replace(original, probe_executions=(replace(original.probe_executions[0], status="failed"),)),
            "probe_truncated": replace(original, probe_executions=(replace(original.probe_executions[0], truncated=True),)),
            "missing_probe": replace(original, probe_executions=()),
            "unresolved_check_ref": replace(original, checks=(replace(original.checks[0], execution_refs=("candidate-exec", "missing-exec")),)),
            "wrong_probe": replace(original, probe_executions=(replace(original.probe_executions[0], probe_id="another-probe"),)),
            "duplicate_execution_id": replace(original, probe_executions=(replace(original.probe_executions[0], execution_id="candidate-exec"),)),
        }
        for label, value in variants.items():
            with self.subTest(label=label):
                workflow = ReviewWorkflow("m1")
                workflow.mark_structurally_valid()
                workflow.mark_candidate_executed()
                workflow.submit_review_package(value, review_agent_verdict="pass")
                self.assertEqual(workflow.state, "independently_reviewed")

    def test_no_automatic_completion_method_exists(self):
        self.assertFalse(hasattr(ReviewWorkflow("m1"), "complete"))


if __name__ == "__main__":
    unittest.main()
