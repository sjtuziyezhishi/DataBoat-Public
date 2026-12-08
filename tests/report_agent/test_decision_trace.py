import json
import unittest

from report_agent.domain.artifacts import DecisionClaim, DecisionTrace


class DecisionTraceTests(unittest.TestCase):
    def test_trace_is_evidence_backed_and_json_safe(self):
        claim = DecisionClaim(
            stage="planner",
            claim="Use the U9 receivables fact as the candidate source.",
            evidence_refs=("schema:u9.receivables", "mapping:sample-12"),
            severity="info",
        )
        trace = DecisionTrace(report_id="m1", claims=(claim,))

        payload = trace.to_dict()
        self.assertEqual(payload["report_id"], "m1")
        self.assertEqual(payload["claims"][0]["stage"], "planner")
        self.assertNotIn("chain_of_thought", json.dumps(payload))
        json.dumps(payload)

    def test_claim_requires_stage_claim_and_evidence(self):
        with self.assertRaises(ValueError):
            DecisionClaim("", "claim", ("schema:x",))
        with self.assertRaises(ValueError):
            DecisionClaim("planner", "", ("schema:x",))
        with self.assertRaises(ValueError):
            DecisionClaim("planner", "claim", ())

    def test_claim_rejects_unknown_severity(self):
        with self.assertRaises(ValueError):
            DecisionClaim("reviewer", "risk", ("check:1",), severity="secret")

    def test_trace_rejects_empty_claims(self):
        with self.assertRaises(ValueError):
            DecisionTrace(report_id="m1", claims=())

    def test_public_contract_has_no_private_reasoning_field(self):
        fields = DecisionClaim.__dataclass_fields__
        self.assertNotIn("reasoning", fields)
        self.assertNotIn("chain_of_thought", fields)
        self.assertNotIn("scratchpad", fields)


if __name__ == "__main__":
    unittest.main()
