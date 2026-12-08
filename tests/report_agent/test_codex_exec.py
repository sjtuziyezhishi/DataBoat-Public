import json
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from report_agent.agents.base import DeterministicHardFailure, RetryableGenerationError
from report_agent.agents.codex_exec import (
    CodexExecClient,
    CodexExecConfig,
    CommandResult,
)


class FakeRunner:
    def __init__(self, *, response=None, stdout="", returncode=0, error=None):
        self.response = response or {"report_id": "r1"}
        self.stdout = stdout
        self.returncode = returncode
        self.error = error
        self.calls = []

    def run(self, argv, *, input_text, cwd, env, timeout_seconds):
        self.calls.append((argv, input_text, cwd, env, timeout_seconds))
        if self.error:
            raise self.error
        output_path = Path(argv[argv.index("--output-last-message") + 1])
        output_path.write_text(json.dumps(self.response), encoding="utf-8")
        schema_path = Path(argv[argv.index("--output-schema") + 1])
        self.schema_seen = json.loads(schema_path.read_text(encoding="utf-8"))
        return CommandResult(self.returncode, self.stdout, "private diagnostic")


class CodexExecClientTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def config(self, **overrides):
        values = {
            "workspace": self.workspace,
            "codex_home": self.workspace / "codex-home",
            "model": "gpt-5-codex",
            "timeout_seconds": 45,
        }
        values.update(overrides)
        return CodexExecConfig(**values)

    def test_invokes_codex_with_read_only_structured_output_and_usage(self):
        stdout = "\n".join([
            json.dumps({"type": "thread.started", "thread_id": "t-1"}),
            json.dumps({"type": "turn.completed", "usage": {
                "input_tokens": 11, "cached_input_tokens": 4, "output_tokens": 7
            }}),
        ])
        runner = FakeRunner(response={"report_id": "r1"}, stdout=stdout)
        client = CodexExecClient(self.config(), runner=runner)

        result = client.invoke(
            stage="requirement",
            instructions="Normalize the request.",
            payload={"request": "receivables"},
            output_schema={"type": "object", "required": ["report_id"]},
        )

        argv, prompt, cwd, env, timeout = runner.calls[0]
        self.assertEqual(argv[:2], ["codex", "exec"])
        self.assertEqual(argv[argv.index("--sandbox") + 1], "read-only")
        self.assertNotIn("danger-full-access", argv)
        self.assertIn("--skip-git-repo-check", argv)
        self.assertIn("--ignore-user-config", argv)
        self.assertIn("--ephemeral", argv)
        self.assertIn('features.shell_tool=false', argv)
        self.assertIn('features.multi_agent=false', argv)
        self.assertIn('web_search="disabled"', argv)
        self.assertIn('model_reasoning_effort="low"', argv)
        self.assertEqual(argv[argv.index("--model") + 1], "gpt-5-codex")
        # Hosted Windows can expose TEMP via an 8.3 alias; the runtime resolves it.
        self.assertEqual(cwd, self.workspace.resolve())
        self.assertEqual(env["CODEX_HOME"], str((self.workspace / "codex-home").resolve()))
        self.assertNotIn("U9_DATABASE_PASSWORD", env)
        self.assertEqual(timeout, 45)
        self.assertIn('"receivables"', prompt)
        self.assertEqual(runner.schema_seen["required"], ["report_id"])
        self.assertEqual(result.data, {"report_id": "r1"})
        self.assertEqual(result.usage.input_tokens, 11)
        self.assertEqual(result.usage.output_tokens, 7)
        self.assertEqual(result.thread_id, "t-1")

    def test_child_environment_uses_allowlist_not_host_secrets(self):
        runner = FakeRunner(stdout=json.dumps({
            "type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}
        }))
        with patch.dict("os.environ", {"PATH": "safe-path", "U9_DATABASE_PASSWORD": "secret"}, clear=True):
            CodexExecClient(self.config(), runner=runner).invoke(
                "requirement", "Normalize.", {}, {"type": "object"}
            )
        env = runner.calls[0][3]
        self.assertEqual(env["PATH"], "safe-path")
        self.assertNotIn("U9_DATABASE_PASSWORD", env)

    def test_prompt_json_is_compact_and_lossless(self):
        payload = {"evidence": ["中文 field", {"value": "keep : spaces"}], "empty": None}
        prompt = CodexExecClient._build_prompt("Plan.", payload)
        encoded = prompt.split("INPUT JSON:\n", 1)[1]
        self.assertEqual(json.loads(encoded), payload)
        self.assertEqual(encoded, json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")))

    def test_usage_only_counts_completed_turns_and_sums_them(self):
        events = [
            {"type": "item.completed", "usage": {"input_tokens": 900, "output_tokens": 900}},
            {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 3}},
            {"type": "turn.completed", "usage": {"input_tokens": 7, "output_tokens": 2}},
        ]
        parsed = CodexExecClient._parse_events("\n".join(map(json.dumps, events)))
        self.assertEqual(parsed, (17, 5, "", True))

    def test_malformed_usage_fails_closed_without_parser_crash(self):
        for bad in [True, -1, "abc", "12", 1.5, None]:
            with self.subTest(bad=bad):
                stdout = json.dumps({"type": "turn.completed", "usage": {"input_tokens": bad, "output_tokens": 1}})
                with self.assertRaisesRegex(DeterministicHardFailure, "usage"):
                    CodexExecClient(self.config(), runner=FakeRunner(stdout=stdout)).invoke(
                        "worker", "Generate.", {}, {"type": "object"})

    def test_receipt_attests_only_evidence_ids_from_actual_serialized_input(self):
        audit = self.workspace / "audit"
        runner = FakeRunner(stdout=json.dumps({"type":"turn.completed","usage":{"input_tokens":3,"output_tokens":2}}))
        payload = {"context":{"evidence":{
            "source_sql_sha256":"a" * 64,
            "runtime_observations":{"source_bundle_hash":"b" * 64,"observations":[
                {"observation_id":"measured-grain","metrics":{"private_row":"do-not-save"}}]},
            "migration_decisions":{"decisions":[{"id":"pending-oa","instruction":"private-instruction"}]},
            "record_catalog":{"private-schema":"do-not-save"}}}}
        CodexExecClient(self.config(audit_directory=audit), runner=runner).invoke(
            "worker", "private instructions", payload, {"type":"object"})
        receipt = json.loads(next((audit / "invocations").glob("*.json")).read_text())
        provenance = receipt["input_provenance"]
        self.assertEqual(provenance["observation_ids"], ["measured-grain"])
        self.assertEqual(provenance["migration_decision_ids"], ["pending-oa"])
        self.assertEqual(provenance["source_sql_sha256"], "a" * 64)
        self.assertEqual(provenance["source_bundle_hash"], "b" * 64)
        import hashlib
        self.assertEqual(receipt["prompt_sha256"], hashlib.sha256(runner.calls[0][1].encode()).hexdigest())
        for private in ("do-not-save", "private-instruction", "private-schema"):
            self.assertNotIn(private, json.dumps(receipt))

    def test_invocation_receipt_has_usage_and_no_prompt_or_stderr(self):
        audit = self.workspace / "audit"
        runner = FakeRunner(stdout=json.dumps({"type": "turn.completed", "usage": {
            "input_tokens": 20, "cached_input_tokens": 8, "output_tokens": 3}}))
        CodexExecClient(self.config(audit_directory=audit), runner=runner).invoke(
            "worker", "Generate.", {"secret_marker": "private-input-sentinel"}, {"type": "object"})
        files = list((audit / "invocations").glob("*.json"))
        self.assertEqual(len(files), 1)
        record = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual(record["status"], "succeeded")
        self.assertEqual(record["cached_input_tokens"], 8)
        self.assertEqual(record["usage"]["input_tokens"], 20)
        self.assertGreater(record["prompt_utf8_bytes"], 0)
        self.assertEqual(len(record["prompt_sha256"]), 64)
        self.assertNotIn("private-input-sentinel", files[0].read_text(encoding="utf-8"))
        self.assertNotIn("private diagnostic", files[0].read_text(encoding="utf-8"))

    def test_timeout_receipt_records_unknown_usage_without_raw_output(self):
        audit = self.workspace / "audit"
        runner = FakeRunner(error=subprocess.TimeoutExpired(["codex"], 5, output=b"private-event-sentinel"))
        with self.assertRaises(RetryableGenerationError):
            CodexExecClient(self.config(audit_directory=audit), runner=runner).invoke(
                "worker", "Generate.", {}, {"type": "object"})
        record_file = next((audit / "invocations").glob("*.json"))
        record = json.loads(record_file.read_text(encoding="utf-8"))
        self.assertEqual(record["status"], "failed")
        self.assertIsNone(record["usage"])
        self.assertEqual(record["error_type"], "RetryableGenerationError")
        self.assertNotIn("private-event-sentinel", record_file.read_text(encoding="utf-8"))

    def test_corrupt_json_event_cannot_certify_partial_usage(self):
        good = json.dumps({"type": "turn.completed", "usage": {"input_tokens": 2, "output_tokens": 1}})
        for bad in ['{"type":"turn.completed","usage":{"input_tokens":' + '9' * 5000 + '}}', '[' * 2000 + '0' + ']' * 2000]:
            with self.subTest(size=len(bad)):
                with self.assertRaisesRegex(DeterministicHardFailure, "usage"):
                    CodexExecClient(self.config(), runner=FakeRunner(stdout=good+'\n'+bad)).invoke(
                        "worker", "Generate.", {}, {"type": "object"})

    def test_non_object_event_cannot_certify_partial_usage(self):
        good = json.dumps({"type": "turn.completed", "usage": {"input_tokens": 2, "output_tokens": 1}})
        for bad in ('[]', '[{}]', 'null', '0', '"unexpected"'):
            with self.subTest(event=bad):
                with self.assertRaisesRegex(DeterministicHardFailure, "usage"):
                    CodexExecClient(self.config(), runner=FakeRunner(stdout=good+'\n'+bad)).invoke(
                        "worker", "Generate.", {}, {"type": "object"})

    def test_audit_failure_does_not_retry_successful_call_or_lose_usage(self):
        audit = self.workspace / "audit"
        runner = FakeRunner(stdout=json.dumps({"type": "turn.completed", "usage": {"input_tokens": 4, "output_tokens": 2}}))
        with patch("report_agent.agents.codex_exec.record_invocation", side_effect=OSError("receipt unavailable")), self.assertRaisesRegex(DeterministicHardFailure, "metadata") as raised:
            CodexExecClient(self.config(audit_directory=audit), runner=runner).invoke(
                "worker", "Generate.", {}, {"type": "object"})
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(raised.exception.usage.total_tokens, 6)

    def test_audit_failure_preserves_original_runtime_error(self):
        audit = self.workspace / "audit"
        with patch("report_agent.agents.codex_exec.record_invocation", side_effect=OSError("receipt unavailable")), self.assertRaisesRegex(RetryableGenerationError, "timed out"):
            CodexExecClient(self.config(audit_directory=audit), runner=FakeRunner(
                error=subprocess.TimeoutExpired(["codex"], 5))).invoke(
                    "worker", "Generate.", {}, {"type": "object"})

    def test_missing_usage_fails_closed_instead_of_reporting_zero(self):
        with self.assertRaisesRegex(DeterministicHardFailure, "usage"):
            CodexExecClient(self.config(), runner=FakeRunner(stdout="{}")).invoke(
                "requirement", "Normalize.", {}, {"type": "object"}
            )

    def test_empty_usage_object_is_not_treated_as_complete_zero_usage(self):
        stdout = json.dumps({"type": "turn.completed", "usage": {}})
        with self.assertRaisesRegex(DeterministicHardFailure, "usage") as raised:
            CodexExecClient(self.config(), runner=FakeRunner(stdout=stdout)).invoke(
                "requirement", "Normalize.", {}, {"type": "object"}
            )
        self.assertFalse(raised.exception.usage_complete)

    def test_missing_output_retains_known_usage(self):
        class NoOutputRunner(FakeRunner):
            def run(self, argv, **kwargs):
                return CommandResult(0, json.dumps({
                    "type": "turn.completed",
                    "usage": {"input_tokens": 5, "output_tokens": 2},
                }), "")

        with self.assertRaisesRegex(DeterministicHardFailure, "structured") as raised:
            CodexExecClient(self.config(), runner=NoOutputRunner()).invoke(
                "worker", "Generate.", {}, {"type": "object"}
            )
        self.assertEqual(raised.exception.usage.total_tokens, 7)
        self.assertTrue(raised.exception.usage_complete)

    def test_non_object_output_retains_known_usage(self):
        stdout = json.dumps({
            "type": "turn.completed",
            "usage": {"input_tokens": 4, "output_tokens": 3},
        })
        runner = FakeRunner(response=["not", "an", "object"], stdout=stdout)
        with self.assertRaisesRegex(DeterministicHardFailure, "JSON object") as raised:
            CodexExecClient(self.config(), runner=runner).invoke(
                "planner", "Plan.", {}, {"type": "object"}
            )
        self.assertEqual(raised.exception.usage.total_tokens, 7)

    def test_rejects_any_sandbox_other_than_read_only(self):
        with self.assertRaises(ValueError):
            self.config(sandbox="workspace-write")

    def test_rejects_unbounded_reasoning_configuration(self):
        with self.assertRaises(ValueError):
            self.config(reasoning_effort="ultra")

    def test_timeout_is_retryable(self):
        runner = FakeRunner(error=subprocess.TimeoutExpired(["codex"], 5))
        with self.assertRaisesRegex(RetryableGenerationError, "timed out"):
            CodexExecClient(self.config(), runner=runner).invoke(
                "worker", "Generate SQL.", {}, {"type": "object"}
            )

    def test_nonzero_exit_is_retryable_without_leaking_stderr(self):
        runner = FakeRunner(returncode=2)
        with self.assertRaisesRegex(RetryableGenerationError, "exit code 2") as raised:
            CodexExecClient(self.config(), runner=runner).invoke(
                "worker", "Generate SQL.", {}, {"type": "object"}
            )
        self.assertNotIn("private diagnostic", str(raised.exception))

    def test_malformed_final_json_is_deterministic_failure(self):
        class BadJsonRunner(FakeRunner):
            def run(self, argv, **kwargs):
                output_path = Path(argv[argv.index("--output-last-message") + 1])
                output_path.write_text("not json", encoding="utf-8")
                return CommandResult(0, "", "")

        with self.assertRaisesRegex(DeterministicHardFailure, "valid JSON"):
            CodexExecClient(self.config(), runner=BadJsonRunner()).invoke(
                "planner", "Plan.", {}, {"type": "object"}
            )


if __name__ == "__main__":
    unittest.main()
