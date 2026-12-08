import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from report_agent.evaluation.score_replay import audit_score_artifacts


class ScoreReplayTests(unittest.TestCase):
    def test_pinned_offline_replay_preserves_strict_score_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);result=root/'result.json'
            result.write_text(json.dumps({'state':'failed','field_accuracy':0,'score':0,'field_metrics':{
                'expected_fields':1,'evaluated_fields':1,'expected_field_denominator_complete':True,
                'evaluation_coverage':1,'views':[{'id':'v','comparison_scope':'column_multiset_only',
                    'fields':[{'name':'a','state':'incorrect','matched_cells':1,'expected_cells':2}]}]}}))
            pin=hashlib.sha256(result.read_bytes()).hexdigest();job=root/'job.json'
            job.write_text(json.dumps({'entries':[{'case_id':'case','round':'R0','result_file':'result.json',
                                                  'result_sha256':pin}]}))
            report=audit_score_artifacts(job,root/'out')
            self.assertEqual(report['model_calls'],0)
            self.assertEqual(report['database_calls'],0)
            self.assertEqual(report['entries'][0]['scorecard']['value_overlap_accuracy'],50)
            self.assertEqual(report['entries'][0]['primary_score'],50)
            self.assertEqual(report['entries'][0]['primary_metric'],'value_overlap_accuracy')
            self.assertEqual(report['entries'][0]['strict_score_preserved'],0)
            self.assertIsNone(report['entries'][0]['full_required_scope_accuracy'])
            self.assertEqual(hashlib.sha256(result.read_bytes()).hexdigest(),pin)
            with self.assertRaises(FileExistsError):audit_score_artifacts(job,root/'out')
            result.write_text('{}')
            with self.assertRaises(ValueError):audit_score_artifacts(job,root/'bad')
            self.assertFalse((root/'bad').exists())

    def test_execution_failure_is_not_zero_in_replay(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);result=root/'result.json';result.write_text('{"state":"execution_failed"}')
            job=root/'job.json';job.write_text(json.dumps({'entries':[{'case_id':'case','round':'R0',
              'result_file':'result.json','result_sha256':hashlib.sha256(result.read_bytes()).hexdigest()}]}))
            r=audit_score_artifacts(job,root/'out')['entries'][0]
            self.assertIsNone(r['scorecard']['value_overlap_accuracy'])
            self.assertEqual(r['execution_state'],'execution_failed')


if __name__=='__main__':unittest.main()
