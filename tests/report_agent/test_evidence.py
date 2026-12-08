import unittest

from report_agent.evidence.models import CandidateEvidenceSet, EvidencePack
from report_agent.evidence.views import evidence_view


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.candidates = CandidateEvidenceSet(
            report_id="m1",
            schema_hash="schema-v1",
            corpus_hash="corpus-v1",
            schema_refs=("u9:ar.header", "u9:ar.line"),
            mapping_refs=("mapping:customer",),
            skill_refs=("skill:ar-join:v1", "skill:unselected:v1"),
            probe_refs=("probe:overlap:1",),
            retrieval_budget=20,
        )
        self.pack = EvidencePack.from_expert(
            self.candidates,
            selected_schema_refs=("u9:ar.header",),
            selected_mapping_refs=("mapping:customer",),
            selected_skill_refs=("skill:ar-join:v1",),
            unresolved_questions=("Which accounting date is authoritative?",),
            evidence_refs=("probe:overlap:1",),
        )

    def test_candidate_and_pack_hashes_are_stable_and_sensitive(self):
        same = CandidateEvidenceSet(
            "m1", "schema-v1", "corpus-v1",
            ("u9:ar.header", "u9:ar.line"), ("mapping:customer",),
            ("skill:ar-join:v1", "skill:unselected:v1"), ("probe:overlap:1",), 20,
        )
        changed = CandidateEvidenceSet(
            "m1", "schema-v1", "corpus-v1", ("u9:ar.header",),
            ("mapping:customer",), ("skill:ar-join:v1", "skill:unselected:v1"), ("probe:overlap:1",), 20,
        )
        self.assertEqual(self.candidates.snapshot_hash, same.snapshot_hash)
        self.assertNotEqual(self.candidates.snapshot_hash, changed.snapshot_hash)
        self.assertEqual(self.pack.candidate_snapshot_hash, self.candidates.snapshot_hash)

    def test_expert_selection_must_come_from_frozen_candidates(self):
        with self.assertRaisesRegex(ValueError, "selected schema"):
            EvidencePack.from_expert(
                self.candidates,
                selected_schema_refs=("u9:unknown",),
                selected_mapping_refs=(),
                selected_skill_refs=(),
                unresolved_questions=(),
                evidence_refs=(),
            )
        with self.assertRaisesRegex(ValueError, "evidence refs"):
            EvidencePack.from_expert(
                self.candidates,
                selected_schema_refs=("u9:ar.header",),
                selected_mapping_refs=(),
                selected_skill_refs=(),
                unresolved_questions=(),
                evidence_refs=("invented:evidence",),
            )

    def test_direct_pack_preserves_candidates_without_claiming_curation(self):
        pack = EvidencePack.for_planner_direct(self.candidates)
        self.assertEqual(pack.preparation_mode, "planner_direct")
        self.assertEqual(pack.selected_schema_refs, ())
        self.assertEqual(pack.candidate_schema_refs, self.candidates.schema_refs)
        self.assertEqual(pack.curated_by, "none")
        worker = evidence_view(pack, "worker")
        self.assertEqual(worker["allowed_schema_refs"], list(self.candidates.schema_refs))
        self.assertEqual(worker["allowed_mapping_refs"], list(self.candidates.mapping_refs))
        self.assertEqual(worker["skill_refs"], list(self.candidates.skill_refs))

    def test_role_views_enforce_least_privilege(self):
        requirement = evidence_view(self.pack, "requirement")
        planner = evidence_view(self.pack, "planner")
        worker = evidence_view(self.pack, "worker")
        supervisor = evidence_view(self.pack, "supervisor")
        reviewer = evidence_view(self.pack, "reviewer")
        self.assertNotIn("unresolved_questions", planner)
        self.assertNotIn("unresolved_questions", reviewer)
        self.assertEqual(self.pack.unresolved_questions, ("Which accounting date is authoritative?",))

        self.assertNotIn("candidate_schema_refs", requirement)
        self.assertEqual(planner["candidate_schema_refs"], ["u9:ar.header", "u9:ar.line"])
        self.assertNotIn("candidate_schema_refs", worker)
        self.assertEqual(worker["allowed_schema_refs"], ["u9:ar.header"])
        self.assertEqual(worker["skill_refs"], ["skill:ar-join:v1"])
        self.assertNotIn("candidate_schema_refs", supervisor)
        self.assertEqual(reviewer["candidate_schema_refs"], planner["candidate_schema_refs"])
        with self.assertRaises(ValueError):
            evidence_view(self.pack, "publisher")


if __name__ == "__main__":
    unittest.main()
