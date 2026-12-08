import unittest

from report_agent.agents.base import DeterministicHardFailure
from report_agent.domain.artifacts import (
    DecisionClaim,
    DecisionTrace,
    ModelUsage,
    QueryPlan,
    ReportSpec,
    ReviewEvidence,
    SQLCandidate,
)
from report_agent.evaluation.cases import BenchmarkCase, ExperimentControls
from report_agent.evaluation.metrics import aggregate_metrics
from report_agent.evaluation.runner import BenchmarkRunner
from report_agent.orchestration.variants import (
    ArchitectureVariant,
    ArtifactBundle,
    VariantRunResult,
)


class FakeRunner:
    def __init__(self, variant, tokens, retry_budget=2):
        self.variant = variant
        self.tokens = tokens
        self.retry_budget = retry_budget

    def run(self, context):
        spec = ReportSpec(context.report_id, "migration", "U9", context.request_text)
        plan = QueryPlan(context.report_id, ("plan",))
        sql = SQLCandidate(context.report_id, "SELECT TOP 10 id FROM target", "tsql")
        review = ReviewEvidence(context.report_id, "pass", ("safety",))
        trace = DecisionTrace(
            context.report_id,
            (DecisionClaim("runner", "candidate", ("case:" + context.report_id,)),),
        )
        bundle = ArtifactBundle(spec, plan, sql, review, trace)
        usage = ModelUsage("run", self.tokens - 1, 1, "same-model")
        return VariantRunResult(
            self.variant, "awaiting_human", bundle, (usage,), (self.variant.value,)
        )


class FailingRunner:
    def __init__(self, usage=None, retry_budget=2):
        self.usage = usage
        self.retry_budget = retry_budget

    def run(self, context):
        error = DeterministicHardFailure("generation failed", usage=self.usage)
        error.retries = 1
        raise error


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.controls = ExperimentControls(
            model="same-model",
            schema_hash="schema-v1",
            evidence_hash="evidence-v1",
            retry_budget=2,
            execution_budget=3,
        )
        self.case = BenchmarkCase("case-1", "m1", "migrate report", self.controls)
        self.runners = {
            ArchitectureVariant.PIPELINE_A: FakeRunner(ArchitectureVariant.PIPELINE_A, 12),
            ArchitectureVariant.SUPERVISOR_B: FakeRunner(ArchitectureVariant.SUPERVISOR_B, 9),
            ArchitectureVariant.MONOLITHIC_C: FakeRunner(ArchitectureVariant.MONOLITHIC_C, 4),
        }

    def test_controls_fingerprint_is_deterministic_and_sensitive(self):
        self.assertEqual(self.controls.fingerprint(), self.controls.fingerprint())
        changed = ExperimentControls("same-model", "schema-v2", "evidence-v1", 2, 3)
        self.assertNotEqual(self.controls.fingerprint(), changed.fingerprint())

    def test_runner_executes_all_variants_with_one_controls_fingerprint(self):
        records = BenchmarkRunner(self.runners).run_case(self.case)
        self.assertEqual(len(records), 3)
        self.assertEqual({r.controls_fingerprint for r in records}, {self.controls.fingerprint()})
        self.assertEqual({r.state for r in records}, {"awaiting_human"})

    def test_runner_rejects_missing_variant(self):
        runners = dict(self.runners)
        del runners[ArchitectureVariant.MONOLITHIC_C]
        with self.assertRaises(ValueError):
            BenchmarkRunner(runners)

    def test_runner_rejects_retry_budget_drift(self):
        runners = dict(self.runners)
        runners[ArchitectureVariant.PIPELINE_A] = FakeRunner(
            ArchitectureVariant.PIPELINE_A, 12, retry_budget=1
        )
        with self.assertRaisesRegex(ValueError, "retry budget"):
            BenchmarkRunner(runners).run_case(self.case)

    def test_runner_records_failed_generation_and_known_token_usage(self):
        runners = dict(self.runners)
        runners[ArchitectureVariant.PIPELINE_A] = FailingRunner(
            ModelUsage("worker", 7, 3, "same-model")
        )
        records = BenchmarkRunner(runners).run_case(self.case)
        failed = records[0]
        self.assertEqual(failed.state, "failed")
        self.assertEqual(failed.total_tokens, 10)
        self.assertEqual(failed.retries, 1)
        self.assertTrue(failed.token_usage_complete)
        self.assertEqual(failed.error_type, "DeterministicHardFailure")

    def test_runner_marks_failed_usage_incomplete_when_runtime_has_no_counts(self):
        runners = dict(self.runners)
        runners[ArchitectureVariant.PIPELINE_A] = FailingRunner()
        failed = BenchmarkRunner(runners).run_case(self.case)[0]
        self.assertEqual(failed.total_tokens, 0)
        self.assertFalse(failed.token_usage_complete)

    def test_metrics_leave_accuracy_null_until_human_labels_exist(self):
        records = BenchmarkRunner(self.runners).run_case(self.case)
        metrics = aggregate_metrics(records)
        self.assertIsNone(metrics[ArchitectureVariant.PIPELINE_A].human_accuracy)
        self.assertEqual(metrics[ArchitectureVariant.MONOLITHIC_C].total_tokens, 4)

        labeled = [record.with_human_decision(True) for record in records]
        labeled_metrics = aggregate_metrics(labeled)
        self.assertEqual(labeled_metrics[ArchitectureVariant.PIPELINE_A].human_accuracy, 1.0)


if __name__ == "__main__":
    unittest.main()
