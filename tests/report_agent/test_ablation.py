import unittest

from report_agent.agents.base import AgentResult, RetryableGenerationError
from report_agent.domain.artifacts import (
    DecisionClaim,
    DecisionTrace,
    ModelUsage,
    QueryPlan,
    ReportSpec,
    ReviewEvidence,
    SQLCandidate,
)
from report_agent.evaluation.ablation import AblationMatrixRunner
from report_agent.evaluation.cases import BenchmarkCase, ExperimentControls
from report_agent.evidence.models import CandidateEvidenceSet, EvidenceSelection
from report_agent.evidence.preparation import EvidencePreparationService
from report_agent.orchestration.variants import (
    ArchitectureVariant,
    ArtifactBundle,
    VariantRunResult,
)


class Retriever:
    def __init__(self, candidates):
        self.candidates = candidates
        self.calls = 0

    def retrieve(self, report_id, request_text):
        self.calls += 1
        return self.candidates


class Expert:
    def __init__(self, candidates):
        self.candidates = candidates
        self.calls = 0
        self.retry_budget = 1

    def run(self, value):
        self.calls += 1
        return AgentResult(
            EvidenceSelection(
                value["report_id"], self.candidates.snapshot_hash,
                (self.candidates.schema_refs[0],), self.candidates.mapping_refs,
                self.candidates.skill_refs, (), self.candidates.probe_refs,
            ),
            ModelUsage("data_expert", 5, 2, "same-model"),
        )


class Runner:
    def __init__(self, architecture, pack, seen):
        self.architecture = architecture
        self.pack = pack
        self.seen = seen
        self.retry_budget = 1

    def run(self, context):
        self.seen.append((self.architecture, self.pack))
        spec = ReportSpec(context.report_id, "migration", "U9", context.request_text)
        plan = QueryPlan(context.report_id, ("plan",))
        sql = SQLCandidate(context.report_id, "SELECT TOP 10 id FROM t", "tsql")
        review = ReviewEvidence(context.report_id, "needs_human")
        trace = DecisionTrace(
            context.report_id,
            (DecisionClaim("reviewer", "Needs approval.", ("evidence:1",)),),
        )
        return VariantRunResult(
            self.architecture, "awaiting_human",
            ArtifactBundle(spec, plan, sql, review, trace),
            (ModelUsage("generation", 10, 2, "same-model"),),
            (self.architecture.value,),
        )


class AblationTests(unittest.TestCase):
    def setUp(self):
        self.candidates = CandidateEvidenceSet(
            "m1", "schema-v1", "corpus-v1",
            ("schema:header", "schema:line"), ("mapping:1",),
            ("skill:1",), ("probe:1",), 20,
        )
        self.retriever = Retriever(self.candidates)
        self.expert = Expert(self.candidates)
        self.seen = []
        controls = ExperimentControls(
            "same-model", "schema-v1", self.candidates.snapshot_hash, 1, 1
        )
        self.case = BenchmarkCase("case-1", "m1", "migrate receivables", controls)

    def test_runs_six_cells_and_reuses_one_pack_per_preparation_arm(self):
        matrix = AblationMatrixRunner(
            EvidencePreparationService(self.retriever, self.expert),
            lambda architecture, pack: Runner(architecture, pack, self.seen),
        )
        records = matrix.run_case(self.case)

        self.assertEqual(len(records), 6)
        self.assertEqual({r.state for r in records}, {"awaiting_human"})
        self.assertEqual(
            {r.controls_fingerprint for r in records},
            {self.case.controls.fingerprint()},
        )
        self.assertEqual({r.preparation_mode for r in records}, {"expert", "planner_direct"})
        self.assertEqual({r.architecture for r in records}, set(ArchitectureVariant))
        self.assertEqual(self.expert.calls, 1)
        self.assertEqual(self.retriever.calls, 1)
        expert_packs = [pack for _, pack in self.seen if pack.preparation_mode == "expert"]
        direct_packs = [pack for _, pack in self.seen if pack.preparation_mode == "planner_direct"]
        self.assertEqual(len({id(pack) for pack in expert_packs}), 1)
        self.assertEqual(len({id(pack) for pack in direct_packs}), 1)
        expert_records = [r for r in records if r.preparation_mode == "expert"]
        self.assertEqual({r.shared_preparation_tokens for r in expert_records}, {7})
        self.assertEqual({r.amortized_preparation_tokens for r in expert_records}, {7 / 3})
        self.assertEqual({r.generation_tokens for r in records}, {12})
        self.assertEqual({r.standalone_total_tokens for r in expert_records}, {19})
        self.assertEqual({r.amortized_total_tokens for r in expert_records}, {12 + 7 / 3})

    def test_records_one_failed_architecture_cell_and_continues(self):
        class FailingRunner(Runner):
            def run(self, context):
                raise RetryableGenerationError(
                    "failed", usage=ModelUsage("generation", 3, 1, "same-model")
                )

        def factory(architecture, pack):
            if architecture is ArchitectureVariant.SUPERVISOR_B and pack.preparation_mode == "expert":
                return FailingRunner(architecture, pack, self.seen)
            return Runner(architecture, pack, self.seen)

        records = AblationMatrixRunner(
            EvidencePreparationService(self.retriever, self.expert), factory
        ).run_case(self.case)
        self.assertEqual(len(records), 6)
        failed = [record for record in records if record.state == "failed"]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0].generation_tokens, 4)
        self.assertEqual(failed[0].error_type, "RetryableGenerationError")

    def test_records_failed_expert_arm_and_still_runs_direct_arm(self):
        class FailingExpert(Expert):
            def run(self, value):
                self.calls += 1
                raise RetryableGenerationError(
                    "expert failed", usage=ModelUsage("data_expert", 4, 1, "same-model")
                )

        records = AblationMatrixRunner(
            EvidencePreparationService(
                self.retriever, FailingExpert(self.candidates)
            ),
            lambda architecture, pack: Runner(architecture, pack, self.seen),
        ).run_case(self.case)

        self.assertEqual(len(records), 6)
        expert_records = [r for r in records if r.preparation_mode == "expert"]
        direct_records = [r for r in records if r.preparation_mode == "planner_direct"]
        self.assertEqual({r.state for r in expert_records}, {"failed"})
        self.assertEqual({r.shared_preparation_tokens for r in expert_records}, {5})
        self.assertEqual({r.error_type for r in expert_records}, {"RetryableGenerationError"})
        self.assertEqual({r.state for r in direct_records}, {"awaiting_human"})

    def test_rejects_retry_budget_drift_before_running_cells(self):
        self.expert.retry_budget = 2
        matrix = AblationMatrixRunner(
            EvidencePreparationService(self.retriever, self.expert),
            lambda architecture, pack: Runner(architecture, pack, self.seen),
        )
        with self.assertRaisesRegex(ValueError, "Data Expert retry budget"):
            matrix.run_case(self.case)

    def test_invalid_expert_refs_are_discarded_and_both_arms_continue(self):
        class InventingExpert(Expert):
            def run(self, value):
                self.calls += 1
                return AgentResult(
                    EvidenceSelection(
                        value["report_id"], self.candidates.snapshot_hash,
                        ("schema:invented",), (), (), (), (),
                    ),
                    ModelUsage("data_expert", 6, 2, "same-model"),
                    attempts=2,
                    usage_complete=False,
                )

        records = AblationMatrixRunner(
            EvidencePreparationService(
                self.retriever, InventingExpert(self.candidates)
            ),
            lambda architecture, pack: Runner(architecture, pack, self.seen),
        ).run_case(self.case)
        expert_records = [r for r in records if r.preparation_mode == "expert"]
        direct_records = [r for r in records if r.preparation_mode == "planner_direct"]
        self.assertEqual({r.state for r in expert_records}, {"awaiting_human"})
        self.assertEqual({r.shared_preparation_tokens for r in expert_records}, {8})
        self.assertEqual({r.preparation_retries for r in expert_records}, {1})
        self.assertEqual({r.token_usage_complete for r in expert_records}, {False})
        self.assertEqual({r.state for r in direct_records}, {"awaiting_human"})
        expert_packs = [pack for _, pack in self.seen if pack.preparation_mode == "expert"]
        self.assertEqual({pack.selected_schema_refs for pack in expert_packs}, {()})
        self.assertTrue(all(
            "outside the frozen candidate set" in pack.unresolved_questions[-1]
            for pack in expert_packs
        ))

    def test_rejects_candidate_snapshot_drift(self):
        bad_controls = ExperimentControls("same-model", "schema-v1", "stale", 1, 1)
        bad_case = BenchmarkCase("case-1", "m1", "migrate receivables", bad_controls)
        matrix = AblationMatrixRunner(
            EvidencePreparationService(self.retriever, self.expert),
            lambda architecture, pack: Runner(architecture, pack, self.seen),
        )
        with self.assertRaisesRegex(ValueError, "candidate snapshot"):
            matrix.run_case(bad_case)


if __name__ == "__main__":
    unittest.main()
