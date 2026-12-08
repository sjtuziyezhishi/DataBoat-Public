import unittest

from report_agent.agents.base import DeterministicHardFailure, RetryableGenerationError
from report_agent.agents.codex_exec import CodexRuntimeResult
from report_agent.agents.codex_stage import CodexStageAgent, RepairInput, RetryingStageAgent
from report_agent.agents.codecs import (
    MONOLITHIC_PROPOSAL_CODEC,
    QUERY_PLAN_CODEC,
    REPORT_SPEC_CODEC,
    REVIEW_EVIDENCE_CODEC,
    SQL_CANDIDATE_CODEC,
    SUPERVISOR_DECISION_CODEC,
)
from report_agent.domain.artifacts import ModelUsage, QueryPlan, ReportSpec
from report_agent.orchestration.variants import MonolithicProposal, SupervisorDecision


class StubClient:
    def __init__(self, data):
        self.data = data
        self.calls = []

    def invoke(self, stage, instructions, payload, output_schema):
        self.calls.append((stage, instructions, payload, output_schema))
        return CodexRuntimeResult(self.data, ModelUsage(stage, 5, 3, "codex"), "t-1")


class SequenceClient:
    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = []

    def invoke(self, stage, instructions, payload, output_schema):
        self.calls.append((stage, instructions, payload, output_schema))
        data = self.payloads[len(self.calls) - 1]
        return CodexRuntimeResult(data, ModelUsage(stage, 5, 3, "codex"), "t-1")


class CodexStageTests(unittest.TestCase):
    def test_repair_input_retains_original_input_and_public_diagnostic(self):
        repair = RepairInput(
            original_input={"report_id": "dataset-001"},
            rejected_artifact={"sql": "SELECT a.dyear FROM dbo.t a"},
            validation_error="column 'dyear' is not authorized for table dbo.t",
            attempt_number=2,
            remaining_repairs=0,
        )

        self.assertEqual(repair.original_input["report_id"], "dataset-001")
        self.assertEqual(repair.attempt_number, 2)
        self.assertEqual(repair.remaining_repairs, 0)

    def test_retryable_validation_error_retains_rejected_artifact(self):
        artifact = {"sql": "SELECT a.dyear FROM dbo.t a"}
        error = RetryableGenerationError(
            "invalid worker output",
            artifact=artifact,
            validation_error="wrong table scope",
        )

        self.assertEqual(error.artifact, artifact)
        self.assertEqual(error.validation_error, "wrong table scope")

    def test_validation_retry_receives_rejected_artifact_and_error(self):
        first_candidate = {
            "report_id": "r1", "sql": "SELECT a.dyear FROM dbo.t a",
            "dialect": "tsql", "assumptions": [], "version": 1,
        }
        corrected_candidate = {
            "report_id": "r1", "sql": "SELECT TOP 10 a.id FROM dbo.t a",
            "dialect": "tsql", "assumptions": [], "version": 1,
        }
        client = SequenceClient([first_candidate, corrected_candidate])
        expected_error = "column 'dyear' is not authorized for table dbo.t"

        def validator(artifact, _value):
            if "dyear" in artifact.sql:
                raise ValueError(expected_error)

        original_input = {"report_id": "r1", "plan": "frozen"}
        agent = RetryingStageAgent(
            CodexStageAgent(
                "worker", "Generate SQL.", SQL_CANDIDATE_CODEC, client,
                output_validator=validator,
            ),
            retry_budget=1,
        )

        result = agent.run(original_input)

        second_payload = client.calls[1][2]
        self.assertEqual(second_payload["input"]["original_input"], original_input)
        self.assertEqual(second_payload["input"]["rejected_artifact"], first_candidate)
        self.assertEqual(second_payload["input"]["validation_error"], expected_error)
        self.assertEqual(result.attempts, 2)
        self.assertEqual(result.validation_errors, (expected_error,))
        self.assertEqual(result.rejected_artifacts[0].sql, first_candidate["sql"])
        self.assertEqual(result.usage.total_tokens, 16)

    def test_repeated_validation_failure_exposes_last_candidate(self):
        first_candidate = {
            "report_id": "r1", "sql": "SELECT a.dyear FROM dbo.t a",
            "dialect": "tsql", "assumptions": [], "version": 1,
        }
        second_candidate = {
            "report_id": "r1", "sql": "SELECT b.dyear FROM dbo.t b",
            "dialect": "tsql", "assumptions": [], "version": 1,
        }
        client = SequenceClient([first_candidate, second_candidate])

        def validator(artifact, _value):
            raise ValueError(f"wrong table scope: {artifact.sql}")

        agent = RetryingStageAgent(
            CodexStageAgent(
                "worker", "Generate SQL.", SQL_CANDIDATE_CODEC, client,
                output_validator=validator,
            ),
            retry_budget=1,
        )

        with self.assertRaises(RetryableGenerationError) as raised:
            agent.run({"report_id": "r1"})

        error = raised.exception
        self.assertEqual(error.attempts, 2)
        self.assertEqual(len(error.validation_errors), 2)
        self.assertEqual(error.last_rejected_artifact.sql, second_candidate["sql"])
        self.assertEqual(error.usage.total_tokens, 16)

    def test_output_validation_failure_uses_bounded_retry_budget(self):
        payload = {
            "report_id": "r1", "sql": "SELECT TOP 10 id FROM t",
            "dialect": "tsql", "assumptions": [], "version": 1,
        }
        calls = []

        def validator(_artifact, _value):
            calls.append("validate")
            if len(calls) == 1:
                raise ValueError("wrong table scope")

        agent = RetryingStageAgent(
            CodexStageAgent(
                "worker", "Generate SQL.", SQL_CANDIDATE_CODEC,
                StubClient(payload), output_validator=validator,
            ),
            retry_budget=1,
        )

        result = agent.run("input")

        self.assertEqual(result.attempts, 2)
        self.assertEqual(result.usage.total_tokens, 16)

    def test_stage_serializes_input_decodes_typed_artifact_and_preserves_usage(self):
        client = StubClient({
            "report_id": "r1", "steps": ["inspect mappings"],
            "schema_refs": ["schema:u9"], "mapping_evidence_refs": ["mapping:1"],
            "identifier_hypotheses": [],
            "version": 1,
        })
        agent = CodexStageAgent(
            "planner", "Create a bounded query plan.", QUERY_PLAN_CODEC, client,
            context={"schema_hash": "abc"},
        )

        result = agent.run(ReportSpec("r1", "migration", "U9", "receivables"))

        self.assertIsInstance(result.artifact, QueryPlan)
        self.assertEqual(result.artifact.steps, ("inspect mappings",))
        self.assertEqual(result.usage.total_tokens, 8)
        _, _, payload, schema = client.calls[0]
        self.assertEqual(payload["input"]["report_id"], "r1")
        self.assertEqual(payload["context"]["schema_hash"], "abc")
        self.assertIn("required", schema)

    def test_model_output_shape_failure_is_bounded_repairable(self):
        agent = CodexStageAgent(
            "requirement", "Normalize.", REPORT_SPEC_CODEC,
            StubClient({"report_id": "r1"}),
        )
        with self.assertRaisesRegex(
            RetryableGenerationError, "invalid requirement output: object keys mismatch"
        ):
            agent.run("raw request")

    def test_stage_rejects_report_identity_drift(self):
        client = StubClient({
            "report_id": "wrong", "source_mode": "migration", "target_system": "U9",
            "request_text": "x", "source_report_id": "u8-r1", "version": 1,
        })
        agent = CodexStageAgent(
            "requirement", "Normalize.", REPORT_SPEC_CODEC, client,
            context={"report_id": "r1"},
        )
        with self.assertRaisesRegex(DeterministicHardFailure, "report identity"):
            agent.run("raw request")

    def test_requirement_rejects_source_mode_or_target_drift(self):
        client = StubClient({
            "report_id": "r1", "source_mode": "online", "target_system": "U8",
            "request_text": "x", "source_report_id": "u8-r1", "version": 1,
        })
        agent = CodexStageAgent(
            "requirement", "Normalize.", REPORT_SPEC_CODEC, client,
            context={"report_id": "r1", "source_mode": "migration", "target_system": "U9"},
        )
        with self.assertRaisesRegex(DeterministicHardFailure, "context drift"):
            agent.run("raw request")

    def test_all_role_codecs_decode_existing_domain_types(self):
        fixtures = [
            (REPORT_SPEC_CODEC, {
                "report_id": "r1", "source_mode": "migration", "target_system": "U9",
                "request_text": "x", "source_report_id": "u8-r1", "version": 1,
            }, ReportSpec),
            (SQL_CANDIDATE_CODEC, {
                "report_id": "r1", "sql": "SELECT TOP 10 id FROM t", "dialect": "tsql",
                "assumptions": ["mapping:1"], "version": 1,
            }, object),
            (REVIEW_EVIDENCE_CODEC, {
                "report_id": "r1", "verdict": "needs_human", "checks": ["read-only"],
                "notes": [], "execution_refs": [], "version": 1,
            }, object),
            (SUPERVISOR_DECISION_CODEC, {
                "specialists": ["planner", "worker", "reviewer"],
                "evidence_ref": "trace:selection",
            }, SupervisorDecision),
        ]
        for codec, payload, expected in fixtures:
            with self.subTest(codec=codec.name):
                self.assertIsInstance(codec.decode(payload), expected)

    def test_monolithic_codec_decodes_nested_proposal_and_public_trace(self):
        payload = {
            "report_spec": {
                "report_id": "r1", "source_mode": "migration", "target_system": "U9",
                "request_text": "x", "source_report_id": "u8-r1", "version": 1,
            },
            "query_plan": {
                "report_id": "r1", "steps": ["plan"], "schema_refs": ["schema:u9"],
                "mapping_evidence_refs": ["mapping:1"],
                "identifier_hypotheses": [], "version": 1,
            },
            "sql_candidate": {
                "report_id": "r1", "sql": "SELECT TOP 10 id FROM t", "dialect": "tsql",
                "assumptions": [], "version": 1,
            },
            "review_evidence": {
                "report_id": "r1", "verdict": "needs_human", "checks": ["read-only"],
                "notes": [], "execution_refs": [], "version": 1,
            },
            "decision_trace": {
                "report_id": "r1", "version": 1,
                "claims": [{
                    "stage": "planner", "claim": "Used mapped field.",
                    "evidence_refs": ["mapping:1"], "severity": "info",
                }],
            },
        }

        proposal = MONOLITHIC_PROPOSAL_CODEC.decode(payload)

        self.assertIsInstance(proposal, MonolithicProposal)
        self.assertEqual(proposal.decision_trace.claims[0].evidence_refs, ("mapping:1",))


if __name__ == "__main__":
    unittest.main()
