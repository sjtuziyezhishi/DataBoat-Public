import tempfile
import unittest
from pathlib import Path

from report_agent.domain.artifacts import HumanDecision, ReportSpec
from report_agent.storage.store import Store


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "report-agent.sqlite3"
        self.store = Store(self.db_path)

    def tearDown(self):
        self.store.close()
        self.temp_dir.cleanup()

    def test_schema_is_initialized(self):
        tables = self.store.table_names()
        self.assertTrue(
            {
                "report_skus",
                "artifacts",
                "runs",
                "stage_attempts",
                "model_usage",
                "execution_references",
                "review_evidence",
                "review_packages",
                "review_package_decisions",
                "human_decisions",
                "policies",
                "audit_events",
            }.issubset(tables)
        )

    def test_artifact_round_trip(self):
        spec = ReportSpec(
            report_id="r1",
            source_mode="migration",
            target_system="U9",
            request_text="Inventory report",
        )
        self.store.save_artifact("ReportSpec", spec)
        stored = self.store.load_artifact("r1", "ReportSpec", 1)
        self.assertEqual(stored, spec.to_dict())

    def test_run_events_are_append_only(self):
        self.store.create_run("run-1", "r1")
        self.store.append_event("run-1", "created", {"source": "migration"})
        self.store.append_event("run-1", "planned", {"attempt": 1})
        events = self.store.events("run-1")
        self.assertEqual([event["event_type"] for event in events], ["created", "planned"])
        self.assertLess(events[0]["event_id"], events[1]["event_id"])

    def test_stage_attempt_is_idempotent(self):
        self.store.create_run("run-1", "r1")
        first = self.store.record_stage_attempt("run-1", "worker", 1, "succeeded")
        second = self.store.record_stage_attempt("run-1", "worker", 1, "failed")
        self.assertTrue(first)
        self.assertFalse(second)
        self.assertEqual(self.store.stage_attempt_count("run-1"), 1)

    def test_usage_aggregation_and_idempotency(self):
        self.store.create_run("run-1", "r1")
        self.assertTrue(
            self.store.record_usage(
                run_id="run-1",
                stage="worker",
                input_tokens=10,
                output_tokens=5,
                attempt=1,
            )
        )
        self.assertFalse(
            self.store.record_usage(
                run_id="run-1",
                stage="worker",
                input_tokens=99,
                output_tokens=99,
                attempt=1,
            )
        )
        self.store.record_usage(
            run_id="run-1", stage="reviewer", input_tokens=3, output_tokens=2, attempt=1
        )
        self.assertEqual(self.store.total_tokens("run-1"), 20)

    def test_human_decision_history_is_preserved(self):
        self.store.record_human_decision(
            HumanDecision(
                report_id="r1",
                decision="needs_changes",
                reviewer_id="reviewer-1",
                comment="Check the date boundary",
            )
        )
        self.store.record_human_decision(
            HumanDecision(
                report_id="r1",
                decision="approved",
                reviewer_id="reviewer-1",
            )
        )
        history = self.store.human_decisions("r1")
        self.assertEqual([item["decision"] for item in history], ["needs_changes", "approved"])

    def test_execution_storage_accepts_reference_not_raw_rows(self):
        self.store.record_execution_reference(
            report_id="r1",
            execution_id="exec-1",
            source="mock-u9",
            result_ref="protected://results/exec-1",
        )
        stored = self.store.execution_reference("exec-1")
        self.assertEqual(stored["result_ref"], "protected://results/exec-1")
        self.assertNotIn("rows", stored)

    def test_review_package_and_decisions_are_append_only_and_hash_bound(self):
        payload = {"report_id": "r1", "package_hash": "hash-1"}
        self.store.record_review_package("r1", "hash-1", payload)
        self.store.record_review_package("r1", "hash-2", {**payload, "package_hash": "hash-2"})
        self.assertEqual(self.store.latest_review_package_hash("r1"), "hash-2")

        decision_id = self.store.record_review_package_decision(
            report_id="r1",
            package_hash="hash-2",
            decision="approved",
            reviewer_id="authorized-reviewer",
            comment="verified",
        )
        self.assertGreater(decision_id, 0)
        history = self.store.review_package_decisions("r1")
        self.assertEqual(history[0]["package_hash"], "hash-2")
        self.assertEqual(history[0]["decision"], "approved")

        with self.assertRaises(ValueError):
            self.store.record_review_package_decision(
                report_id="r1",
                package_hash="hash-1",
                decision="approved",
                reviewer_id="authorized-reviewer",
            )


if __name__ == "__main__":
    unittest.main()
