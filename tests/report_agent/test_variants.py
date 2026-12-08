import unittest

from report_agent.agents.base import AgentResult, RetryableGenerationError
from report_agent.domain.artifacts import (
    DecisionClaim,
    DecisionTrace,
    IdentifierHypothesis,
    ModelUsage,
    QueryPlan,
    ReportSpec,
    ReviewEvidence,
    SQLCandidate,
)
from report_agent.orchestration.variants import (
    ArchitectureVariant,
    MonolithicCRunner,
    MonolithicProposal,
    PlanningInput,
    PipelineARunner,
    ReviewInput,
    SupervisorBRunner,
    SupervisorDecision,
    VariantContext,
    WorkerInput,
)


class ScriptedAgent:
    def __init__(self, stage, artifact, calls, *, validation_errors=(), rejected_artifacts=()):
        self.stage = stage
        self.artifact = artifact
        self.calls = calls
        self.validation_errors = validation_errors
        self.rejected_artifacts = rejected_artifacts

    def run(self, value):
        self.calls.append((self.stage, value))
        return AgentResult(
            self.artifact,
            ModelUsage(self.stage, 2, 1, "test-model"),
            validation_errors=self.validation_errors,
            rejected_artifacts=self.rejected_artifacts,
        )


class FailingAgent:
    def run(self, _value):
        raise RetryableGenerationError("worker failed")


class VariantTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.context = VariantContext("run-1", "m1", "migrate receivables")
        self.spec = ReportSpec("m1", "migration", "U9", "migrate receivables")
        self.plan = QueryPlan("m1", ("map receivables",), ("schema:u9",), ("mapping:1",))
        self.sql = SQLCandidate("m1", "SELECT TOP 10 id FROM receivables", "tsql")
        self.review = ReviewEvidence("m1", "pass", ("read-only",))
        self.trace = DecisionTrace(
            "m1", (DecisionClaim("planner", "Mapped receivables.", ("mapping:1",)),)
        )

    def test_pipeline_a_returns_common_bundle_and_waits_for_human(self):
        runner = PipelineARunner(
            ScriptedAgent("requirement", self.spec, self.calls),
            ScriptedAgent("planner", self.plan, self.calls),
            ScriptedAgent("worker", self.sql, self.calls),
            ScriptedAgent("reviewer", self.review, self.calls),
            trace_builder=lambda bundle: self.trace,
        )

        result = runner.run(self.context)

        self.assertEqual(result.variant, ArchitectureVariant.PIPELINE_A)
        self.assertEqual(result.state, "awaiting_human")
        self.assertEqual(result.bundle.sql_candidate, self.sql)
        self.assertEqual(result.bundle.decision_trace, self.trace)
        self.assertEqual(result.selected_stages, ("requirement", "planner", "worker", "reviewer"))
        self.assertEqual(result.total_tokens, 12)
        self.assertIsInstance(self.calls[1][1], PlanningInput)
        self.assertIsInstance(self.calls[2][1], WorkerInput)
        self.assertEqual(self.calls[2][1].report_spec, self.spec)
        self.assertIsInstance(self.calls[3][1], ReviewInput)
        self.assertEqual(self.calls[3][1].query_plan, self.plan)
        self.assertEqual(self.calls[3][1].sql_candidate, self.sql)

    def test_supervisor_b_records_selected_specialists(self):
        decision = SupervisorDecision(("planner", "worker", "reviewer"), "trace:selection")
        agents = {
            "planner": ScriptedAgent("planner", self.plan, self.calls),
            "worker": ScriptedAgent("worker", self.sql, self.calls),
            "reviewer": ScriptedAgent("reviewer", self.review, self.calls),
        }
        runner = SupervisorBRunner(
            ScriptedAgent("supervisor", decision, self.calls),
            agents,
            initial_spec=self.spec,
            trace_builder=lambda bundle, selected: self.trace,
        )

        result = runner.run(self.context)

        self.assertEqual(result.variant, ArchitectureVariant.SUPERVISOR_B)
        self.assertEqual(result.state, "awaiting_human")
        self.assertEqual(result.selected_stages, decision.specialists)
        self.assertEqual(result.total_tokens, 12)

    def test_monolithic_c_uses_one_model_call_and_cannot_publish(self):
        proposal = MonolithicProposal(self.spec, self.plan, self.sql, self.review, self.trace)
        runner = MonolithicCRunner(ScriptedAgent("monolithic", proposal, self.calls))

        result = runner.run(self.context)

        self.assertEqual(result.variant, ArchitectureVariant.MONOLITHIC_C)
        self.assertEqual(result.state, "awaiting_human")
        self.assertEqual(result.selected_stages, ("monolithic",))
        self.assertEqual(result.total_tokens, 3)
        self.assertFalse(hasattr(result, "published"))

    def test_pipeline_a_exposes_worker_repair_audit(self):
        rejected = SQLCandidate("m1", "SELECT TOP 10 a.dyear FROM t a", "tsql")
        runner = PipelineARunner(
            ScriptedAgent("requirement", self.spec, self.calls),
            ScriptedAgent("planner", self.plan, self.calls),
            ScriptedAgent(
                "worker", self.sql, self.calls,
                validation_errors=("wrong table scope",),
                rejected_artifacts=(rejected,),
            ),
            ScriptedAgent("reviewer", self.review, self.calls),
            trace_builder=lambda bundle: self.trace,
        )

        result = runner.run(self.context)

        self.assertEqual(result.validation_errors, ("wrong table scope",))
        self.assertEqual(result.rejected_artifacts, (rejected,))

    def test_supervisor_b_exposes_worker_repair_audit(self):
        rejected = SQLCandidate("m1", "SELECT TOP 10 a.dyear FROM t a", "tsql")
        decision = SupervisorDecision(("planner", "worker", "reviewer"), "trace:selection")
        agents = {
            "planner": ScriptedAgent("planner", self.plan, self.calls),
            "worker": ScriptedAgent(
                "worker", self.sql, self.calls,
                validation_errors=("wrong table scope",),
                rejected_artifacts=(rejected,),
            ),
            "reviewer": ScriptedAgent("reviewer", self.review, self.calls),
        }

        result = SupervisorBRunner(
            ScriptedAgent("supervisor", decision, self.calls), agents,
            initial_spec=self.spec, trace_builder=lambda bundle, selected: self.trace,
        ).run(self.context)

        self.assertEqual(result.validation_errors, ("wrong table scope",))
        self.assertEqual(result.rejected_artifacts, (rejected,))

    def test_monolithic_c_exposes_repair_audit(self):
        proposal = MonolithicProposal(self.spec, self.plan, self.sql, self.review, self.trace)
        rejected = MonolithicProposal(self.spec, self.plan, self.sql, self.review, self.trace)
        agent = ScriptedAgent(
            "monolithic", proposal, self.calls,
            validation_errors=("wrong table scope",),
            rejected_artifacts=(rejected,),
        )

        result = MonolithicCRunner(agent).run(self.context)

        self.assertEqual(result.validation_errors, ("wrong table scope",))
        self.assertEqual(result.rejected_artifacts, (rejected,))

    def test_supervisor_rejects_unknown_or_unsafe_stage_sets(self):
        for specialists in [(), ("publisher",), ("planner", "worker")]:
            with self.subTest(specialists=specialists):
                decision = SupervisorDecision(specialists, "trace:selection")
                runner = SupervisorBRunner(
                    ScriptedAgent("supervisor", decision, []), {}, initial_spec=self.spec,
                    trace_builder=lambda bundle, selected: self.trace,
                )
                with self.assertRaises(ValueError):
                    runner.run(self.context)

    def test_pipeline_rejects_pass_when_plan_contains_hypothesis(self):
        hypothesis = IdentifierHypothesis(
            "column", "AR_DemoBatch.Customer_ID", ("schema:u9:logical:Customer",),
            "join_key", "medium", "Closest frozen semantic match.",
            "A wrong key can change report membership.",
        )
        plan = QueryPlan(
            "m1", ("map",), ("schema:u9:table:AR_DemoBatch",), (),
            (hypothesis,),
        )
        runner = PipelineARunner(
            ScriptedAgent("requirement", self.spec, self.calls),
            ScriptedAgent("planner", plan, self.calls),
            ScriptedAgent("worker", self.sql, self.calls),
            ScriptedAgent("reviewer", self.review, self.calls),
            trace_builder=lambda bundle: self.trace,
        )

        with self.assertRaisesRegex(ValueError, "needs_human"):
            runner.run(self.context)

    def test_pipeline_failure_retains_completed_upstream_artifacts(self):
        runner = PipelineARunner(
            ScriptedAgent("requirement", self.spec, self.calls),
            ScriptedAgent("planner", self.plan, self.calls),
            FailingAgent(),
            ScriptedAgent("reviewer", self.review, self.calls),
            trace_builder=lambda bundle: self.trace,
        )

        with self.assertRaises(RetryableGenerationError) as raised:
            runner.run(self.context)

        self.assertEqual(raised.exception.partial_artifacts, (self.spec, self.plan))

    def test_monolithic_accepts_hypothesis_with_needs_human(self):
        hypothesis = IdentifierHypothesis(
            "column", "AR_DemoBatch.Customer_ID", ("schema:u9:logical:Customer",),
            "join_key", "medium", "Closest frozen semantic match.",
            "A wrong key can change report membership.",
        )
        plan = QueryPlan(
            "m1", ("map",), ("schema:u9:table:AR_DemoBatch",), (),
            (hypothesis,),
        )
        review = ReviewEvidence("m1", "needs_human", ("hypothesis audit",))
        proposal = MonolithicProposal(self.spec, plan, self.sql, review, self.trace)

        result = MonolithicCRunner(
            ScriptedAgent("monolithic", proposal, self.calls)
        ).run(self.context)

        self.assertEqual(result.bundle.review_evidence.verdict, "needs_human")


if __name__ == "__main__":
    unittest.main()
