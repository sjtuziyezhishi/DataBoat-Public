from pathlib import Path
import tempfile
import unittest
from report_agent.agents.generation_runtime_policy import generation_runtime_policy
from report_agent.agents.codex_exec import CodexExecConfig


class GenerationRuntimePolicyTests(unittest.TestCase):
    def test_explicit_native_isolation_is_pinned_without_reference_mounts(self):
        with tempfile.TemporaryDirectory() as d:
            binary=Path(d)/'codex';binary.write_bytes(b'\x7fELFfixture')
            policy=generation_runtime_policy({'EVOQUERY_GENERATION_ISOLATION_BACKEND':'chroot','EVOQUERY_GENERATION_CODEX_BINARY':str(binary)})
            self.assertTrue(policy['enabled']);self.assertFalse(policy['evaluator_files_mounted'])
            self.assertFalse(policy['database_credentials_mounted']);first=policy['native_executable_sha256']
            binary.write_bytes(b'\x7fELFchanged')
            self.assertNotEqual(first,generation_runtime_policy({'EVOQUERY_GENERATION_ISOLATION_BACKEND':'chroot','EVOQUERY_GENERATION_CODEX_BINARY':str(binary)})['native_executable_sha256'])
            cfg=CodexExecConfig(workspace=Path(d),codex_home=Path(d),isolate_review_filesystem=True,filesystem_isolation_backend='chroot',review_native_executable=binary)
            self.assertEqual(cfg.filesystem_isolation_backend,'chroot')
            with self.assertRaises(ValueError):CodexExecConfig(workspace=Path(d),codex_home=Path(d),filesystem_isolation_backend='chroot')

    def test_unknown_backend_or_script_never_falls_back(self):
        self.assertEqual(generation_runtime_policy({}),{'enabled':False})
        for env in [{'EVOQUERY_GENERATION_ISOLATION_BACKEND':'disabled'}, {'EVOQUERY_GENERATION_ISOLATION_BACKEND':'chroot','EVOQUERY_GENERATION_CODEX_BINARY':'/bin/false-does-not-exist'}]:
            with self.assertRaises(ValueError):generation_runtime_policy(env)
