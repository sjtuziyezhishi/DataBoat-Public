import ast,json,tempfile,unittest,subprocess,sys,os
from pathlib import Path
from report_agent.review.lifecycle_check import verify_lifecycle
from report_agent.review import lifecycle_check


class LifecycleTests(unittest.TestCase):
    def test_optimized_python_cannot_remove_acceptance_checks(self):
        tree=ast.parse(Path(lifecycle_check.__file__).read_text(encoding='utf8'))
        self.assertFalse(any(isinstance(node,ast.Assert) for node in ast.walk(tree)))
        result=subprocess.run([sys.executable,'-O','-c',
            'from report_agent.review.lifecycle_check import _require; _require(False,"synthetic-validation-failed")'],
            cwd=lifecycle_check.REPO,capture_output=True,text=True,encoding='utf8',
            env={**os.environ,'PYTHONIOENCODING':'utf-8'})
        self.assertNotEqual(result.returncode,0)
        self.assertIn('synthetic-validation-failed',result.stderr)

    def test_fresh_process_rounds_keep_feedback_and_do_not_inherit_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            output=Path(directory)/'全新会话审核演练'
            result=verify_lifecycle(output)
            self.assertEqual(result['rounds_verified'],3)
            self.assertEqual(result['records_retained'],7)
            self.assertEqual(result['archive_records'],7)
            self.assertTrue(result['fresh_processes'])
            self.assertTrue(result['new_candidate_starts_without_old_final_decisions'])
            self.assertEqual(result['repeat_archive_added'],0)
            self.assertFalse(result['business_databases_accessed'])
            self.assertFalse(result['model_called'])
            self.assertTrue((output/'lifecycle-verification.json').exists())
            with self.assertRaisesRegex(ValueError,'exists'):verify_lifecycle(output)


if __name__=='__main__':unittest.main()
