import unittest

from report_agent.agents.base import AgentResult, DeterministicHardFailure
from report_agent.domain.artifacts import ModelUsage
from report_agent.evidence.models import CandidateEvidenceSet, EvidenceSelection
from report_agent.evidence.preparation import (
    DataPreparationMode,
    EvidencePreparationService,
)


class FrozenRetriever:
    def __init__(self, candidates):
        self.candidates = candidates
        self.calls = []

    def retrieve(self, report_id, request_text):
        self.calls.append((report_id, request_text))
        return self.candidates


class ScriptedExpert:
    def __init__(self, selection):
        self.selection = selection
        self.calls = []
        self.retry_budget = 1

    def run(self, value):
        self.calls.append(value)
        return AgentResult(
            self.selection,
            ModelUsage("data_expert", 8, 3, "same-model"),
        )


class EvidencePreparationTests(unittest.TestCase):
    def setUp(self):
        self.candidates = CandidateEvidenceSet(
            "m1", "schema-v1", "corpus-v1",
            ("schema:header", "schema:line"), ("mapping:customer",),
            ("skill:join:v1",), ("probe:1",), 20,
        )

    def test_expert_curates_frozen_candidates_and_records_usage(self):
        selection = EvidenceSelection(
            "m1", self.candidates.snapshot_hash,
            ("schema:header",), ("mapping:customer",),
            ("skill:join:v1",), ("Confirm accounting date",), ("probe:1",),
        )
        retriever = FrozenRetriever(self.candidates)
        expert = ScriptedExpert(selection)

        result = EvidencePreparationService(retriever, expert).prepare(
            DataPreparationMode.EXPERT, "m1", "migrate receivables"
        )

        self.assertEqual(result.pack.preparation_mode, "expert")
        self.assertEqual(result.pack.selected_schema_refs, ("schema:header",))
        self.assertEqual(result.total_tokens, 11)
        self.assertEqual(result.retries, 0)
        self.assertEqual(len(expert.calls), 1)
        self.assertEqual(expert.calls[0]["candidates"]["snapshot_hash"], self.candidates.snapshot_hash)

    def test_planner_direct_forwards_same_candidates_without_model_usage(self):
        retriever = FrozenRetriever(self.candidates)
        result = EvidencePreparationService(retriever, None).prepare(
            DataPreparationMode.PLANNER_DIRECT, "m1", "migrate receivables"
        )
        self.assertEqual(result.pack.preparation_mode, "planner_direct")
        self.assertEqual(result.pack.candidate_snapshot_hash, self.candidates.snapshot_hash)
        self.assertEqual(result.usages, ())
        self.assertEqual(result.total_tokens, 0)

    def test_rejects_retriever_or_expert_identity_drift(self):
        wrong_candidates = CandidateEvidenceSet(
            "other", "schema-v1", "corpus-v1", ("schema:header",), (), (), (), 10
        )
        with self.assertRaisesRegex(ValueError, "report identity"):
            EvidencePreparationService(FrozenRetriever(wrong_candidates), None).prepare(
                DataPreparationMode.PLANNER_DIRECT, "m1", "request"
            )

        wrong_selection = EvidenceSelection(
            "m1", "wrong-snapshot", ("schema:header",), (), (), (),
            (),
        )
        with self.assertRaisesRegex(DeterministicHardFailure, "frozen evidence") as caught:
            EvidencePreparationService(
                FrozenRetriever(self.candidates), ScriptedExpert(wrong_selection)
            ).prepare(DataPreparationMode.EXPERT, "m1", "request")
        self.assertEqual(caught.exception.usage.total_tokens, 11)

    def test_expert_selection_discards_refs_outside_frozen_candidates(self):
        selection = EvidenceSelection(
            "m1", self.candidates.snapshot_hash,
            ("schema:header", "schema:invented"),
            ("mapping:customer", "mapping:invented"),
            ("skill:join:v1", "skill:invented"),
            ("Confirm accounting date",),
            ("probe:1", "probe:invented"),
        )

        result = EvidencePreparationService(
            FrozenRetriever(self.candidates), ScriptedExpert(selection)
        ).prepare(DataPreparationMode.EXPERT, "m1", "request")

        self.assertEqual(result.pack.selected_schema_refs, ("schema:header",))
        self.assertEqual(result.pack.selected_mapping_refs, ("mapping:customer",))
        self.assertEqual(result.pack.selected_skill_refs, ("skill:join:v1",))
        self.assertEqual(result.pack.evidence_refs, ("probe:1",))
        self.assertIn(
            "Data Expert proposed 4 references outside the frozen candidate set; discarded.",
            result.pack.unresolved_questions,
        )


if __name__ == "__main__":
    unittest.main()
