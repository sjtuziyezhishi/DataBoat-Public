import tempfile
import unittest
import json
from unittest.mock import patch
from pathlib import Path

from report_agent.agents.codex_exec import CodexExecClient, CodexExecConfig, CommandResult
from report_agent.review.runtime_isolation import build_sandbox_command


class ReviewRuntimeIsolationTests(unittest.TestCase):
    def test_sql_stages_disable_tools_and_review_retains_extra_filesystem_isolation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = CodexExecConfig(workspace=root, codex_home=root / "home", isolate_review_filesystem=True)
            argv = CodexExecClient(config)._argv(root / "output.schema.json", root / "last-message.json")
            self.assertIn("features.shell_tool=false", argv)
            self.assertIn("features.multi_agent=false", argv)
            self.assertIn("features.apps=false", argv)
            self.assertIn('web_search="disabled"', argv)
            regular = CodexExecClient(CodexExecConfig(workspace=root, codex_home=root / "home"))
            self.assertIn("features.shell_tool=false", regular._argv(root / "schema", root / "out"))
            self.assertFalse(regular.config.isolate_review_filesystem)

    def test_sandbox_mounts_only_runtime_auth_and_per_call_output_not_project(self):
        with tempfile.TemporaryDirectory(prefix="evoquery-codex-") as directory:
            root = Path(directory)
            binary = root / "native-codex"
            binary.write_bytes(b"\x7fELF-test")
            auth = root / "auth.json"
            auth.write_text("{}", encoding="utf-8")
            schema = root / "output.schema.json"
            schema.write_text("{}", encoding="utf-8")
            output = root / "review-output" / "last-message.json"
            project = root / "enterprise-data"
            project.mkdir()
            argv = ["codex", "exec", "--ignore-user-config", "--ephemeral", "--sandbox", "read-only",
                    "--output-schema", str(schema), "--output-last-message", str(output), "-C", str(project), "-"]
            command = build_sandbox_command(argv, binary=binary, auth_file=auth, environment={})
            self.assertNotIn(str(project), command)
            self.assertIn("/review", command)
            self.assertIn("/codex-home/auth.json", command)
            self.assertNotIn(str(auth.parent / "sessions"), command)
            self.assertIn("--unshare-pid", command)
            self.assertIn("--clearenv", command)

    def test_isolated_review_rejects_user_profiles(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                CodexExecConfig(workspace=Path(directory), codex_home=Path(directory),
                                isolate_review_filesystem=True, profile="generation-profile")

    def test_isolated_invocation_reaches_namespace_wrapper_not_project_cwd(self):
        calls = []
        class Runner:
            def run(self, argv, *, input_text, cwd, env, timeout_seconds):
                calls.append((argv, cwd))
                self.assertion = argv[0] == "bwrap"
                target = Path(argv[argv.index("--bind") + 1])
                (target / "last-message.json").write_text('{"result":"ok"}', encoding="utf-8")
                return CommandResult(0, json.dumps({"type":"turn.completed","usage":{"input_tokens":2,"output_tokens":1}}), "")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "generation"
            project.mkdir()
            home = root / "auth-home"
            home.mkdir()
            (home / "auth.json").write_text("{}", encoding="utf-8")
            binary = root / "native-codex"
            binary.write_bytes(b"\x7fELF-test")
            config = CodexExecConfig(workspace=project, codex_home=home,
                                    isolate_review_filesystem=True, review_native_executable=binary)
            with patch("report_agent.review.runtime_isolation.sys.platform", "linux"):
                result = CodexExecClient(config, runner=Runner()).invoke("review", "Return JSON.", {}, {"type":"object"})
            self.assertEqual(result.data, {"result":"ok"})
            argv, cwd = calls[0]
            self.assertEqual(argv[0], "bwrap")
            self.assertNotEqual(cwd, project)
            self.assertNotIn(str(project), argv)
            self.assertNotIn(str(home), argv)
