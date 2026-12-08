import unittest

from report_agent.domain.artifacts import HumanDecision, ReportSpec, SQLCandidate
from report_agent.policies.compiler import PolicyCompiler
from report_agent.policies.service import AuthorizationError, PolicyService, SchemaMismatchError


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.service = PolicyService()
        self.spec = ReportSpec("r1", "migration", "U9", "inventory")
        self.sql = SQLCandidate("r1", "SELECT id FROM inventory LIMIT 10")

    def test_unapproved_candidate_cannot_publish(self):
        with self.assertRaises(ValueError):
            self.service.publish_exact(self.spec, self.sql, "mock-u9", "schema-1", {}, {"report:read"}, None, ("review:e1",))

    def test_approval_publishes_exact_policy_and_authorizes_each_run(self):
        decision = HumanDecision("r1", "approved", "reviewer-1")
        policy = self.service.publish_exact(self.spec, self.sql, "mock-u9", "schema-1", {"month": "string"}, {"report:read"}, decision, ("review:e1",))
        self.assertEqual(policy.status, "active")
        self.assertEqual(self.service.resolve("r1", "schema-1", {"report:read"}).policy_id, policy.policy_id)
        with self.assertRaises(AuthorizationError): self.service.resolve("r1", "schema-1", set())
        with self.assertRaises(SchemaMismatchError): self.service.resolve("r1", "schema-2", {"report:read"})

    def test_rollback_restores_earlier_version(self):
        approved = HumanDecision("r1", "approved", "reviewer-1")
        first = self.service.publish_exact(self.spec, self.sql, "mock-u9", "schema-1", {}, set(), approved, ("review:1",))
        second = self.service.publish_exact(self.spec, SQLCandidate("r1", "SELECT amount FROM inventory LIMIT 10"), "mock-u9", "schema-1", {}, set(), approved, ("review:2",))
        self.assertEqual(second.version, 2)
        restored = self.service.rollback(first.policy_id, 1)
        self.assertEqual(restored.sql_template, first.sql_template)
        self.assertEqual(restored.version, 3)

    def test_family_merge_stays_pending_until_separate_approval(self):
        compiler = PolicyCompiler()
        proposal = compiler.propose_family("inventory-family", ("policy:r1", "policy:r2"), {"month": "string"})
        self.assertEqual(proposal.status, "pending")
        with self.assertRaises(ValueError): compiler.activate_family(proposal, None)
        active = compiler.activate_family(proposal, HumanDecision("inventory-family", "approved", "reviewer-2"))
        self.assertEqual(active.status, "active")
        self.assertEqual(active.source_policy_ids, proposal.source_policy_ids)


if __name__ == "__main__": unittest.main()
