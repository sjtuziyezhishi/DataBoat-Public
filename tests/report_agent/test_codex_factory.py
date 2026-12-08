import unittest

from report_agent.agents.base import RetryableGenerationError
from report_agent.agents.codex_exec import CodexRuntimeResult
from report_agent.agents.codex_stage import RepairInput
from report_agent.domain.artifacts import (
    IdentifierHypothesis,
    ModelUsage,
    QueryPlan,
    ReportSpec,
    SQLCandidate,
)
from report_agent.evidence.models import CandidateEvidenceSet, EvidencePack
from report_agent.orchestration.codex_factory import (
    CodexAgentContext, CodexVariantFactory, _validate_output_contract,
    _validate_parameter_contract,
)
from report_agent.orchestration.variants import ArchitectureVariant, VariantContext, WorkerInput


def fixtures():
    spec = {
        "report_id": "r1", "source_mode": "migration", "target_system": "U9",
        "request_text": "receivables", "source_report_id": "u8-r1", "version": 1,
    }
    plan = {
        "report_id": "r1", "steps": ["map receivables"], "schema_refs": ["schema:u9"],
        "mapping_evidence_refs": ["mapping:1"], "identifier_hypotheses": [],
        "version": 1,
    }
    sql = {
        "report_id": "r1", "sql": "SELECT TOP 10 id FROM receivables",
        "dialect": "tsql", "assumptions": ["mapping:1"], "version": 1,
    }
    review = {
        "report_id": "r1", "verdict": "needs_human", "checks": ["read-only"],
        "notes": ["requires authorized approval"], "execution_refs": [], "version": 1,
    }
    trace = {
        "report_id": "r1", "version": 1,
        "claims": [{"stage": "planner", "claim": "Used mapping.",
                    "evidence_refs": ["mapping:1"], "severity": "info"}],
    }
    return spec, plan, sql, review, trace


class StageMapClient:
    def __init__(self, outputs):
        self.outputs = outputs
        self.calls = []

    def invoke(self, stage, instructions, payload, output_schema):
        self.calls.append((stage, instructions, payload, output_schema))
        return CodexRuntimeResult(
            self.outputs[stage], ModelUsage(stage, 4, 2, "same-codex-model"), f"t-{stage}"
        )


class FlakyStageMapClient(StageMapClient):
    def __init__(self, outputs):
        super().__init__(outputs)
        self.worker_failed = False

    def invoke(self, stage, instructions, payload, output_schema):
        if stage == "worker" and not self.worker_failed:
            self.worker_failed = True
            self.calls.append((stage, instructions, payload, output_schema))
            raise RetryableGenerationError(
                "temporary", usage=ModelUsage(stage, 3, 1, "same-codex-model")
            )
        return super().invoke(stage, instructions, payload, output_schema)


class CodexFactoryTests(unittest.TestCase):
    def test_model_output_contract_preserves_authored_alias_case(self):
        context=CodexAgentContext(report_id='r1',source_mode='migration',target_system='U9',
                                 source_report_id='fixture',private_source={'source_sql':'SELECT x AS cPOID, y AS cState FROM dbo.source'})
        for role in ['requirement','planner','worker','monolithic']:
            with self.subTest(role=role):
                self.assertEqual(context.to_dict(role)['evidence']['source_output_columns'],['cPOID','cState'])
        context=CodexAgentContext(report_id='r1',source_mode='migration',target_system='U9',
                                 source_report_id='fixture',private_source={'source_sql':'SELECT s.* FROM (SELECT x AS cPOID, y AS cState FROM dbo.source) s'})
        self.assertEqual(context.to_dict('worker')['evidence']['source_output_columns'],['cPOID','cState'])

    def setUp(self):
        self.spec, self.plan, self.sql, self.review, self.trace = fixtures()
        self.context = CodexAgentContext(
            report_id="r1", source_mode="migration", target_system="U9",
            source_report_id="u8-r1", evidence={"schema_refs": ["schema:u9"]},
        )
        self.variant_context = VariantContext("run-1", "r1", "receivables")

    def _hypothesis_context(self):
        candidates = CandidateEvidenceSet(
            "r1", "schema-v1", "corpus-v1",
            (
                "schema:u9:table:AR_DemoBatch",
                "schema:u9:logical:Customer",
                "schema:u9:logical:ReceivableLine",
            ), ("mapping:sample",), (), (), 10,
        )
        return CodexAgentContext(
            report_id="r1", source_mode="migration", target_system="U9",
            evidence_pack=EvidencePack.for_planner_direct(candidates),
        )

    @staticmethod
    def _hypothesis(identifier, evidence_ref="schema:u9:logical:Customer",
                    role="join_key", confidence="medium"):
        return IdentifierHypothesis(
            "column", identifier, (evidence_ref,), role, confidence,
            "Closest frozen semantic match.",
            "A wrong field can change report membership or totals.",
        )

    def test_plan_accepts_hypothesis_citing_frozen_evidence(self):
        plan = QueryPlan(
            "r1", ("align customer",),
            ("schema:u9:table:AR_DemoBatch",), (),
            (self._hypothesis("AR_DemoBatch.Customer_ID"),),
        )

        CodexVariantFactory(StageMapClient({}), self._hypothesis_context())._validate_plan(plan)

    def test_output_contract_requires_every_source_projection(self):
        source = (
            "SELECT CONVERT(varchar(10), @dates, 23) AS dates, *, SUM(a.money)total "
            "FROM (SELECT a.code, (SELECT TOP 1 c.Name FROM Customer c) AS name "
            "FROM Legacy a) a GROUP BY a.code"
        )
        accepted = (
            "SELECT TOP (10) @dates AS dates, c.Code AS code, c.Name AS name, "
            "SUM(l.Amount) AS total FROM Line l JOIN Customer c ON c.ID=l.Customer "
            "GROUP BY c.Code,c.Name"
        )
        _validate_output_contract(source, accepted)

        missing = "SELECT TOP (10) @dates AS dates, c.Code AS code FROM Customer c"
        with self.assertRaisesRegex(ValueError, "missing source output columns: name, total"):
            _validate_output_contract(source, missing)

    def test_parameter_contract_rejects_new_runtime_parameters(self):
        _validate_parameter_contract(
            ("dates", "cinvtype"),
            "SELECT TOP (10) @dates AS dates WHERE @cinvtype IS NULL",
        )
        with self.assertRaisesRegex(ValueError, "undeclared runtime parameters: includedcancelvalue"):
            _validate_parameter_contract(
                ("dates", "cinvtype"),
                "SELECT TOP (10) @dates AS dates WHERE Cancel=@IncludedCancelValue",
            )
        with self.assertRaisesRegex(ValueError, "missing source runtime parameters: cinvtype"):
            _validate_parameter_contract(
                ("dates", "cinvtype"),
                "SELECT TOP (10) @dates AS dates",
            )

    def test_plan_rejects_hypothesis_evidence_outside_frozen_pack(self):
        plan = QueryPlan(
            "r1", ("align customer",),
            ("schema:u9:table:AR_DemoBatch",), (),
            (self._hypothesis("AR_DemoBatch.Customer_ID", "schema:invented"),),
        )

        with self.assertRaisesRegex(ValueError, "hypothesis evidence refs exceed frozen evidence"):
            CodexVariantFactory(
                StageMapClient({}), self._hypothesis_context()
            )._validate_plan(plan)

    def test_plan_rejects_hypothesized_column_without_authorized_table(self):
        plan = QueryPlan(
            "r1", ("align customer",), (), (),
            (self._hypothesis("UnknownTable.Customer_ID"),),
        )

        with self.assertRaisesRegex(ValueError, "hypothesized column table"):
            CodexVariantFactory(
                StageMapClient({}), self._hypothesis_context()
            )._validate_plan(plan)

    def test_plan_rejects_duplicate_hypothesis_targets(self):
        plan = QueryPlan(
            "r1", ("align customer",),
            ("schema:u9:table:AR_DemoBatch",), (),
            (
                self._hypothesis("AR_DemoBatch.Customer_ID"),
                self._hypothesis(
                    "[AR_DemoBatch].[Customer_ID]", role="dimension", confidence="low"
                ),
            ),
        )

        with self.assertRaisesRegex(ValueError, "duplicate hypothesis target"):
            CodexVariantFactory(
                StageMapClient({}), self._hypothesis_context()
            )._validate_plan(plan)

    def test_pipeline_worker_can_use_plan_declared_hypothesis(self):
        context = self._hypothesis_context()
        hypothesis = {
            "identifier_kind": "column",
            "physical_identifier": "AR_DemoBatch.Customer_ID",
            "evidence_refs": ["schema:u9:logical:Customer"],
            "role": "join_key", "confidence": "medium",
            "rationale": "Closest frozen semantic match.",
            "failure_impact": "A wrong key can change report membership.",
        }
        plan = {
            **self.plan,
            "schema_refs": ["schema:u9:table:AR_DemoBatch"],
            "mapping_evidence_refs": [],
            "identifier_hypotheses": [hypothesis],
        }
        sql = {
            **self.sql,
            "sql": "SELECT TOP 10 b.Customer_ID FROM AR_DemoBatch b",
        }
        client = StageMapClient({
            "requirement": self.spec, "planner": plan, "worker": sql,
            "reviewer": {**self.review, "verdict": "pass"},
        })

        with self.assertRaisesRegex(Exception, "needs_human"):
            CodexVariantFactory(client, context).build(
                ArchitectureVariant.PIPELINE_A
            ).run(self.variant_context)

        client.outputs["reviewer"] = {**self.review, "verdict": "needs_human"}
        result = CodexVariantFactory(client, context).build(
            ArchitectureVariant.PIPELINE_A
        ).run(self.variant_context)
        self.assertEqual(result.bundle.review_evidence.verdict, "needs_human")

    def test_worker_repair_is_validated_against_original_frozen_plan(self):
        plan = QueryPlan(
            "r1", ("query receivables",),
            ("schema:u9:table:AR_DemoBatch",), (),
            (self._hypothesis("AR_DemoBatch.Customer_ID"),),
        )
        worker_input = WorkerInput(
            ReportSpec("r1", "migration", "U9", "receivables", "u8-r1"),
            plan,
        )
        repair_input = RepairInput(
            worker_input,
            SQLCandidate(
                "r1", "SELECT TOP 10 b.dyear FROM AR_DemoBatch b", "tsql"
            ),
            "column dyear has no table-scoped evidence",
            2,
            0,
        )
        corrected = SQLCandidate(
            "r1", "SELECT TOP 10 b.Customer_ID FROM AR_DemoBatch b", "tsql"
        )
        factory = CodexVariantFactory(StageMapClient({}), self._hypothesis_context())

        factory._validate_worker(corrected, repair_input)

        unsupported = SQLCandidate(
            "r1", "SELECT TOP 10 b.Invented FROM AR_DemoBatch b", "tsql"
        )
        with self.assertRaises(ValueError):
            factory._validate_worker(unsupported, repair_input)

    def test_pipeline_worker_rejects_identifier_not_declared_by_plan(self):
        context = self._hypothesis_context()
        plan = {
            **self.plan,
            "schema_refs": ["schema:u9:table:AR_DemoBatch"],
            "mapping_evidence_refs": [],
            "identifier_hypotheses": [],
        }
        client = StageMapClient({
            "requirement": self.spec, "planner": plan,
            "worker": {
                **self.sql,
                "sql": "SELECT TOP 10 b.Customer_ID FROM AR_DemoBatch b",
            },
            "reviewer": self.review,
        })

        with self.assertRaisesRegex(Exception, "column evidence"):
            CodexVariantFactory(client, context).build(
                ArchitectureVariant.PIPELINE_A
            ).run(self.variant_context)

    def test_monolithic_hypothesis_requires_needs_human(self):
        context = self._hypothesis_context()
        hypothesis = {
            "identifier_kind": "column",
            "physical_identifier": "AR_DemoBatch.Customer_ID",
            "evidence_refs": ["schema:u9:logical:Customer"],
            "role": "join_key", "confidence": "medium",
            "rationale": "Closest frozen semantic match.",
            "failure_impact": "A wrong key can change report membership.",
        }
        proposal = {
            "report_spec": self.spec,
            "query_plan": {
                **self.plan,
                "schema_refs": ["schema:u9:table:AR_DemoBatch"],
                "mapping_evidence_refs": [],
                "identifier_hypotheses": [hypothesis],
            },
            "sql_candidate": {
                **self.sql,
                "sql": "SELECT TOP 10 b.Customer_ID FROM AR_DemoBatch b",
            },
            "review_evidence": {**self.review, "verdict": "pass"},
            "decision_trace": self.trace,
        }

        runner = CodexVariantFactory(
            StageMapClient({"monolithic": proposal}), context
        ).build(ArchitectureVariant.MONOLITHIC_C)
        with self.assertRaisesRegex(Exception, "needs_human"):
            runner.run(self.variant_context)

    def test_pipeline_a_uses_codex_for_all_four_roles(self):
        client = StageMapClient({
            "requirement": self.spec,
            "planner": {
                **self.plan,
                "schema_refs": ["schema:header"],
                "mapping_evidence_refs": ["mapping:1"],
            },
            "worker": self.sql, "reviewer": self.review,
        })
        runner = CodexVariantFactory(client, self.context).build(ArchitectureVariant.PIPELINE_A)

        result = runner.run(self.variant_context)

        self.assertEqual([call[0] for call in client.calls], [
            "requirement", "planner", "worker", "reviewer"
        ])
        self.assertEqual(result.state, "awaiting_human")
        self.assertEqual(result.total_tokens, 24)
        self.assertTrue(result.bundle.decision_trace.claims)

    def test_supervisor_b_uses_same_codex_client_for_supervisor_and_specialists(self):
        client = StageMapClient({
            "supervisor": {
                "specialists": ["planner", "worker", "reviewer"],
                "evidence_ref": "trace:selection",
            },
            "planner": self.plan, "worker": self.sql, "reviewer": self.review,
        })
        initial_spec = ReportSpec("r1", "migration", "U9", "receivables", "u8-r1")
        client.outputs["requirement"] = self.spec
        runner = CodexVariantFactory(client, self.context).build(ArchitectureVariant.SUPERVISOR_B)

        result = runner.run(self.variant_context)

        self.assertEqual([call[0] for call in client.calls], [
            "requirement", "supervisor", "planner", "worker", "reviewer"
        ])
        self.assertEqual(result.state, "awaiting_human")
        self.assertEqual(result.total_tokens, 30)

    def test_worker_output_must_pass_deterministic_tsql_safety(self):
        selected_plan = {
            **self.plan,
            "schema_refs": ["schema:header"],
            "mapping_evidence_refs": ["mapping:1"],
        }
        client = StageMapClient({
            "requirement": self.spec, "planner": selected_plan,
            "worker": {**self.sql, "sql": "DELETE FROM receivables"},
            "reviewer": self.review,
        })
        runner = CodexVariantFactory(client, self.context).build(ArchitectureVariant.PIPELINE_A)
        with self.assertRaisesRegex(Exception, "validation failed"):
            runner.run(self.variant_context)

    def test_retry_budget_counts_failed_attempt_tokens_and_retries(self):
        client = FlakyStageMapClient({
            "requirement": self.spec, "planner": self.plan,
            "worker": self.sql, "reviewer": self.review,
        })
        runner = CodexVariantFactory(client, self.context).build(ArchitectureVariant.PIPELINE_A)

        result = runner.run(self.variant_context)

        self.assertEqual(result.retries, 1)
        self.assertEqual(result.total_tokens, 28)
        self.assertTrue(result.usage_complete)

    def test_monolithic_c_is_one_codex_call_and_still_waits_for_human(self):
        client = StageMapClient({
            "monolithic": {
                "report_spec": self.spec, "query_plan": self.plan,
                "sql_candidate": self.sql, "review_evidence": self.review,
                "decision_trace": self.trace,
            }
        })
        runner = CodexVariantFactory(client, self.context).build(ArchitectureVariant.MONOLITHIC_C)

        result = runner.run(self.variant_context)

        self.assertEqual([call[0] for call in client.calls], ["monolithic"])
        self.assertEqual(result.state, "awaiting_human")
        self.assertEqual(result.total_tokens, 6)

    def test_every_role_prompt_forbids_direct_database_access_and_private_cot(self):
        outputs = {
            "requirement": self.spec, "planner": self.plan,
            "worker": self.sql, "reviewer": self.review,
        }
        client = StageMapClient(outputs)
        CodexVariantFactory(client, self.context).build(ArchitectureVariant.PIPELINE_A).run(
            self.variant_context
        )
        for _, instructions, _, _ in client.calls:
            self.assertIn("U8/U9", instructions)
            self.assertIn("private chain-of-thought", instructions)

    def test_each_role_receives_only_its_evidence_view(self):
        candidates = CandidateEvidenceSet(
            "r1", "schema-v1", "corpus-v1",
            ("schema:header", "schema:line"), ("mapping:1",),
            ("skill:join:v1",), ("probe:1",), 20,
        )
        pack = EvidencePack.from_expert(
            candidates,
            selected_schema_refs=("schema:header",),
            selected_mapping_refs=("mapping:1",),
            selected_skill_refs=("skill:join:v1",),
            unresolved_questions=("date?",),
            evidence_refs=("probe:1",),
        )
        context = CodexAgentContext(
            report_id="r1", source_mode="migration", target_system="U9",
            source_report_id="u8-r1", evidence_pack=pack,
            evidence={
                "record_catalog": {
                    "schema:header": {"ref_id": "schema:header", "name": "Header"},
                    "schema:line": {"ref_id": "schema:line", "name": "Line"},
                }
            },
        )
        selected_plan = {
            **self.plan,
            "schema_refs": ["schema:header"],
            "mapping_evidence_refs": ["mapping:1"],
        }
        client = StageMapClient({
            "requirement": self.spec, "planner": selected_plan,
            "worker": self.sql, "reviewer": self.review,
        })
        CodexVariantFactory(client, context).build(ArchitectureVariant.PIPELINE_A).run(
            self.variant_context
        )
        views = {
            stage: payload["context"]["evidence"]
            for stage, _, payload, _ in client.calls
        }
        self.assertNotIn("candidate_schema_refs", views["requirement"])
        self.assertNotIn("schema_records", views["requirement"])
        self.assertIn("candidate_schema_refs", views["planner"])
        self.assertEqual(
            [record["ref_id"] for record in views["planner"]["schema_records"]],
            ["schema:header"],
        )
        self.assertNotIn("candidate_schema_refs", views["worker"])
        self.assertEqual(views["worker"]["allowed_schema_refs"], ["schema:header"])
        self.assertIn("candidate_schema_refs", views["reviewer"])

    def test_planner_cannot_invent_refs_outside_frozen_evidence(self):
        candidates = CandidateEvidenceSet(
            "r1", "schema-v1", "corpus-v1", ("schema:allowed",),
            ("mapping:allowed",), (), (), 10,
        )
        pack = EvidencePack.for_planner_direct(candidates)
        context = CodexAgentContext(
            report_id="r1", source_mode="migration", target_system="U9",
            evidence_pack=pack,
        )
        invented_plan = {
            **self.plan,
            "schema_refs": ["schema:invented"],
        }
        client = StageMapClient({
            "requirement": self.spec, "planner": invented_plan,
            "worker": self.sql, "reviewer": self.review,
        })
        runner = CodexVariantFactory(client, context).build(ArchitectureVariant.PIPELINE_A)
        with self.assertRaisesRegex(Exception, "frozen evidence"):
            runner.run(self.variant_context)

    def test_planner_and_reviewer_receive_deterministic_repair_feedback(self):
        context = CodexAgentContext(
            report_id="r1", source_mode="migration", target_system="U9"
        )
        runner = CodexVariantFactory(
            StageMapClient({
                "requirement": self.spec, "planner": self.plan,
                "worker": self.sql, "reviewer": self.review,
            }), context,
        ).build(ArchitectureVariant.PIPELINE_A)
        planner = runner.agents[1].agent
        reviewer = runner.agents[3].agent
        self.assertTrue(planner.validation_feedback)
        self.assertTrue(reviewer.validation_feedback)

    def test_pipeline_worker_rejects_identifier_without_physical_evidence(self):
        candidates = CandidateEvidenceSet(
            "r1", "schema-v1", "corpus-v1",
            ("schema:u9:table:AR_DemoReceivable",), (), (), (), 10,
        )
        pack = EvidencePack.for_planner_direct(candidates)
        context = CodexAgentContext(
            report_id="r1", source_mode="migration", target_system="U9",
            evidence_pack=pack,
        )
        plan = {**self.plan, "schema_refs": ["schema:u9:table:AR_DemoReceivable"],
                "mapping_evidence_refs": []}
        client = StageMapClient({
            "requirement": self.spec, "planner": plan,
            "worker": {**self.sql, "sql": "SELECT TOP 10 InventedColumn FROM AR_DemoReceivable"},
            "reviewer": self.review,
        })
        runner = CodexVariantFactory(client, context).build(ArchitectureVariant.PIPELINE_A)
        with self.assertRaisesRegex(Exception, "validation failed"):
            runner.run(self.variant_context)

    def test_monolithic_rejects_logical_class_as_sql_table(self):
        candidates = CandidateEvidenceSet(
            "r1", "schema-v1", "corpus-v1",
            ("schema:u9:table:AR_DemoReceivable",), (), (), (), 10,
        )
        context = CodexAgentContext(
            report_id="r1", source_mode="migration", target_system="U9",
            evidence_pack=EvidencePack.for_planner_direct(candidates),
        )
        proposal = {
            "report_spec": self.spec,
            "query_plan": {
                **self.plan, "schema_refs": ["schema:u9:table:AR_DemoReceivable"],
                "mapping_evidence_refs": [],
            },
            "sql_candidate": {
                **self.sql, "sql": "SELECT TOP 10 * FROM [UFIDA.U9.AR.DemoReceivable]",
            },
            "review_evidence": self.review,
            "decision_trace": self.trace,
        }
        runner = CodexVariantFactory(
            StageMapClient({"monolithic": proposal}), context
        ).build(ArchitectureVariant.MONOLITHIC_C)
        with self.assertRaisesRegex(Exception, "validation failed"):
            runner.run(self.variant_context)

    def test_monolithic_fails_closed_when_plan_omits_available_physical_table(self):
        candidates = CandidateEvidenceSet(
            "r1", "schema-v1", "corpus-v1",
            (
                "schema:u9:table:AR_DemoReceivable",
                "schema:u9:UFIDA.U9.AR.DemoReceivable",
            ), (), (), (), 10,
        )
        context = CodexAgentContext(
            report_id="r1", source_mode="migration", target_system="U9",
            evidence_pack=EvidencePack.for_planner_direct(candidates),
        )
        proposal = {
            "report_spec": self.spec,
            "query_plan": {
                **self.plan,
                "schema_refs": ["schema:u9:UFIDA.U9.AR.DemoReceivable"],
                "mapping_evidence_refs": [],
            },
            "sql_candidate": {
                **self.sql, "sql": "SELECT TOP 10 * FROM [UFIDA.U9.AR.DemoReceivable]",
            },
            "review_evidence": self.review,
            "decision_trace": self.trace,
        }
        runner = CodexVariantFactory(
            StageMapClient({"monolithic": proposal}), context
        ).build(ArchitectureVariant.MONOLITHIC_C)
        with self.assertRaisesRegex(Exception, "validation failed"):
            runner.run(self.variant_context)


if __name__ == "__main__":
    unittest.main()
