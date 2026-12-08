import json
from pathlib import Path
import tempfile
import unittest

from report_agent.evaluation.baseline_contract import audit_baseline_preservation


class BaselinePreservationTests(unittest.TestCase):
    def test_copied_files_are_equivalent_but_clearing_guides_and_disabling_probe_is_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name,raw in [('source.cpt','source'),('evidence.json','{}'),('requirements.txt','req'),
                             ('contracts.json','[]'),('guides.json','[{"instruction":"known rule"}]'),('empty.json','[]')]:
                (root/name).write_text(raw)
            a={'source_cpt':'source.cpt','evidence_index':'evidence.json','requirements_file':'requirements.txt',
               'source_contracts_file':'contracts.json','human_guides_file':'guides.json',
               'evidence_feedback':{'enabled':True,'max_revisions':2},'output':'old'}
            b={**a,'output':'new'}
            for name,d in [('control.json',a),('baseline.json',b)]:
                (root/name).write_text(json.dumps(d))
            self.assertTrue(audit_baseline_preservation(root/'control.json',root/'baseline.json')['preserved'])
            b.update(human_guides_file='empty.json',evidence_feedback={'enabled':False})
            (root/'baseline.json').write_text(json.dumps(b))
            r=audit_baseline_preservation(root/'control.json',root/'baseline.json')
            self.assertFalse(r['preserved'])
            self.assertIn('existing_guidance_changed',r['violations'])
            self.assertIn('evidence_feedback_policy_changed',r['violations'])
            self.assertEqual(r['control_guide_count'],1)
            self.assertEqual(r['baseline_guide_count'],0)


if __name__=='__main__':unittest.main()
