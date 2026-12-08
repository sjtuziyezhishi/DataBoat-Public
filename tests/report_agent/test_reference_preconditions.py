import hashlib
import unittest
from report_agent.evaluation.reference_preconditions import prepare_reference_preconditions, measure_reference_preconditions, ReferencePreconditionFailed
from report_agent.evaluation.registered_broker import blocked_receipt


class PreconditionsTests(unittest.TestCase):
    def record(self):
        q='SELECT COUNT(*) AS violations FROM line WHERE ship_count<>1'
        return {'id':'one-ship','query':q,'query_sha256':hashlib.sha256(q.encode()).hexdigest(),'purpose':'No repeated line amount'}

    def test_failure_keeps_nonzero_evidence_and_blocks(self):
        plans=prepare_reference_preconditions([self.record()],lambda q:{'bound_query_sha256':'bound'})
        with self.assertRaises(ReferencePreconditionFailed) as caught:
            measure_reference_preconditions(plans,lambda p:{'columns':[{'name':'violations','type':'integer'}],'rows':[[2]]},phase='after')
        receipt=blocked_receipt({'cpt_sha256':'fixed','context':{}},caught.exception)
        self.assertFalse(receipt['complete']);self.assertEqual(receipt['diagnostic']['category'],'reference_contract_precondition_failed')
        self.assertEqual(receipt['reference_precondition_failure'][0]['observed']['rows'],[[2]])

    def test_empty_or_wrong_shape_is_not_zero(self):
        plans=prepare_reference_preconditions([self.record()],lambda q:{'bound_query_sha256':'bound'})
        for rows in [[],[[None]],[[False]],[[0],[0]]]:
            with self.subTest(rows=rows),self.assertRaises(ReferencePreconditionFailed):
                measure_reference_preconditions(plans,lambda p:{'columns':[{'name':'violations','type':'integer'}],'rows':rows},phase='before')
        result=measure_reference_preconditions(plans,lambda p:{'columns':[{'name':'violations','type':'integer'}],'rows':[[0]]},phase='before')
        self.assertTrue(result[0]['passed'])

    def test_tampered_and_duplicate_records_rejected_before_execution(self):
        r=self.record();r['query']+='; DELETE FROM line'
        with self.assertRaises(ValueError):prepare_reference_preconditions([r],lambda q:self.fail('Must fail before compile'))
        with self.assertRaises(ValueError):prepare_reference_preconditions([self.record(),self.record()],lambda q:{})
        with self.assertRaises(ValueError):prepare_reference_preconditions([self.record()],lambda q:(_ for _ in ()).throw(ValueError('unregistered table')))
