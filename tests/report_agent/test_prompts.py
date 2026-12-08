import unittest

from report_agent.agents.prompts import (
    DATA_EXPERT_PROMPT,
    MONOLITHIC_PROMPT,
    PLANNER_PROMPT,
    REVIEWER_PROMPT,
    REVIEW_PROBE_PLANNER_PROMPT,
    WORKER_PROMPT,
)


class SemanticAlignmentPromptTests(unittest.TestCase):
    def test_data_expert_ranks_semantic_candidates_without_requiring_official_mapping(self):
        self.assertIn("official mapping", DATA_EXPERT_PROMPT)
        self.assertIn("semantic hypothesis", DATA_EXPERT_PROMPT)
        self.assertIn("must not by itself block", DATA_EXPERT_PROMPT)

    def test_planner_marks_inferred_correspondence(self):
        self.assertIn("inferred semantic correspondence", PLANNER_PROMPT)
        self.assertIn("direct evidence", PLANNER_PROMPT)
        self.assertIn("identifier_hypotheses", PLANNER_PROMPT)
        self.assertIn("evidence_refs", PLANNER_PROMPT)
        self.assertIn("failure_impact", PLANNER_PROMPT)
        self.assertIn("must declare", PLANNER_PROMPT)
        self.assertIn("amount", PLANNER_PROMPT)
        self.assertIn("date", PLANNER_PROMPT)

    def test_worker_must_return_bounded_candidate_with_assumptions(self):
        self.assertIn("non-empty", WORKER_PROMPT)
        self.assertIn("SELECT TOP", WORKER_PROMPT)
        self.assertIn("assumptions", WORKER_PROMPT)
        self.assertIn("identifier_hypotheses", WORKER_PROMPT)
        self.assertIn("constant-only", WORKER_PROMPT)
        self.assertIn("WHERE 1 = 0", WORKER_PROMPT)
        self.assertIn("SELECT *", WORKER_PROMPT)
        self.assertIn("exact table.column", WORKER_PROMPT)

    def test_sql_agents_receive_bounded_validation_repair_instructions(self):
        for prompt in (WORKER_PROMPT, MONOLITHIC_PROMPT):
            with self.subTest(prompt=prompt[:20]):
                self.assertIn("RepairInput", prompt)
                self.assertIn("smallest correction", prompt)
                self.assertIn("Preserve", prompt)
                self.assertIn("Do not invent identifiers", prompt)

    def test_reviewer_routes_unverified_semantics_to_human(self):
        self.assertIn("needs_human", REVIEWER_PROMPT)
        self.assertIn("semantic correspondence", REVIEWER_PROMPT)
        self.assertIn("identifier_hypotheses", REVIEWER_PROMPT)

    def test_independent_probe_planner_cannot_copy_candidate_sql(self):
        self.assertIn("independent", REVIEW_PROBE_PLANNER_PROMPT)
        self.assertIn("must not copy", REVIEW_PROBE_PLANNER_PROMPT)
        self.assertIn("join cardinality", REVIEW_PROBE_PLANNER_PROMPT)
        self.assertIn("aging", REVIEW_PROBE_PLANNER_PROMPT)

    def test_monolithic_baseline_uses_the_same_semantic_alignment_policy(self):
        self.assertIn("official mapping", MONOLITHIC_PROMPT)
        self.assertIn("semantic hypotheses", MONOLITHIC_PROMPT)
        self.assertIn("identifier_hypotheses", MONOLITHIC_PROMPT)
        self.assertIn("failure_impact", MONOLITHIC_PROMPT)

    def test_sql_agents_distinguish_physical_and_logical_u9_refs(self):
        self.assertIn("schema:u9:table:", WORKER_PROMPT)
        self.assertIn("schema:u9:column:", WORKER_PROMPT)
        self.assertIn("logical", WORKER_PROMPT)
        self.assertIn("schema:u9:table:", MONOLITHIC_PROMPT)
        self.assertIn("assumptions", MONOLITHIC_PROMPT)
        self.assertIn("needs_human", MONOLITHIC_PROMPT)


if __name__ == "__main__":
    unittest.main()
