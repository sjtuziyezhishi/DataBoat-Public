import sys
import tempfile
import unittest
from pathlib import Path

from bridge import Pilot


class PendingBridgeTest(unittest.TestCase):
    def test_pending_reads_owned_session_in_original_interpreter_without_model_calls(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / ".venv/bin").mkdir(parents=True)
            (root / ".venv/bin/python").symlink_to(sys.executable)
            package = root / "src/wenshu/v2"
            package.mkdir(parents=True)
            (package.parent / "__init__.py").write_text("")
            (package / "__init__.py").write_text("")
            (package / "agent.py").write_text('def ask(*args,**kwargs):\n    raise AssertionError("no model calls")\n')
            (package / "context.py").write_text(
                'def identity(subject,department_id):\n'
                '    assert subject.startswith("local-test:DEMO01:feishu-pilot:")\n'
                '    assert department_id=="pilot"\n'
                '    return {"subject":subject}\n'
                'class Memory:\n'
                '    def load(self,sid,grant):\n'
                '        assert sid=="owned-session"\n'
                '        return {"pending_semantic_proposals":{"one":{"id":"one","title":"业务定义",'
                '"content":"定义内容","origin_request_id":"origin","private_path":"/private"}}}\n')
            grant = dict(role="employee", pilot_department="pilot", company="DEMO01", subject="feishu:stable")
            result = Pilot(root).pending(grant, "owned-session")
            self.assertEqual(result["semantics"], [dict(id="one", title="业务定义", content="定义内容",
                                                        origin_request_id="origin")])
            self.assertEqual(result["skills"], [])
            self.assertEqual(Pilot(root).pending(grant, None), {"skills": [], "semantics": []})
