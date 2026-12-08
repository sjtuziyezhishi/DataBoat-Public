import hashlib
from pathlib import Path
import tempfile
import unittest
from report_agent.evaluation.semantic_review import audit_semantic_review


class SemanticReviewTests(unittest.TestCase):
    def test_pinned_technical_review_needs_no_person_and_is_not_company_approval(self):
        with tempfile.TemporaryDirectory() as d:
            f=Path(d)/'definition.txt';f.write_text('observed definition')
            review={'review_kind':'technical_independent','source_cpt_sha256':'source',
                    'reference_cpt_sha256':'reference','rules':[{'id':'status', 'status':'supported',
                    'rationale':'definition maps the field','evidence':[{'file':f.name,
                    'sha256':hashlib.sha256(f.read_bytes()).hexdigest()}]}]}
            def audit():return audit_semantic_review(review,base_dir=d,source_sha256='source',reference_sha256='reference',required_rule_ids=['status'])
            result=audit();self.assertTrue(result['all_rules_supported']);self.assertFalse(result['company_approved'])
            review['rules'].append({**review['rules'][0], 'id':'unexpected'})
            self.assertFalse(audit()['record_valid'])
            review['rules'].pop()
            review['rules'][0]['status']='conflict'
            self.assertTrue(audit()['record_valid']);self.assertFalse(audit()['all_rules_supported'])
            review['rules'][0]['status']='unresolved'
            self.assertTrue(audit()['record_valid']);self.assertFalse(audit()['all_rules_supported'])
            review['rules'][0]['status']='supported';f.write_text('changed definition')
            self.assertFalse(audit()['record_valid'])
            review['source_cpt_sha256']='other-source';self.assertFalse(audit()['record_valid'])

    def test_name_and_free_text_evidence_do_not_certify_reference(self):
        review={'reviewer':'Someone','state':'independently_reviewed','evidence_refs':['nonexistent'],
                'source_cpt_sha256':'source','reference_cpt_sha256':'reference'}
        result=audit_semantic_review(review,base_dir='.',source_sha256='source',reference_sha256='reference',required_rule_ids=['status'])
        self.assertFalse(result['record_valid']);self.assertFalse(result['all_rules_supported'])

    def test_duplicate_rule_and_missing_evidence_rejected(self):
        rule={'id':'same','status':'supported','rationale':'asserted','evidence':[]}
        result=audit_semantic_review({'review_kind':'technical_independent','source_cpt_sha256':'s',
            'reference_cpt_sha256':'r','rules':[rule,rule]},base_dir='.',source_sha256='s',reference_sha256='r')
        self.assertFalse(result['record_valid'])
        self.assertIn('unique_rule_id_required', result['rules'][1]['errors'])
