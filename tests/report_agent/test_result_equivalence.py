import copy, unittest
from report_agent.evaluation.result_equivalence import compare_receipts


class ResultEquivalenceTests(unittest.TestCase):
    def setUp(self):
        self.context = {'target_id':'synthetic-u9', 'data_version':'frozen-1', 'parameters':{'id':'001'}}
        self.a = {'cpt_sha256':'ref', 'context':self.context, 'complete':True, 'truncated':False,
                  'views':{'detail':{'columns':[{'name':'customer','type':'text'}, {'name':'amount','type':'decimal'}],
                                    'rows':[['a','10.00'], ['b','20']]}}}
        self.b = copy.deepcopy(self.a); self.b['cpt_sha256'] = 'candidate'
    def compare(self, **kwargs):
        return compare_receipts(self.a, self.b, reference_sha='ref', candidate_sha='candidate',
                                context=self.context, views=[{'id':'detail', **kwargs}])
    def test_column_and_row_order_not_sql_text(self):
        self.b['views']['detail'] = {'columns':[{'name':'amount','type':'decimal'},{'name':'customer','type':'text'}], 'rows':[['20.0','b'],['10','a']]}
        self.assertEqual(self.compare()['score'],100)
    def test_same_total_different_customer_is_wrong(self):
        self.b['views']['detail']['rows']=[['a','20'],['b','10']]
        self.assertEqual(self.compare()['state'],'failed')
    def test_duplicates_are_not_deduplicated(self):
        self.b['views']['detail']['rows'].append(['a','10'])
        self.assertEqual(self.compare()['score'],0)
    def test_null_not_zero(self):
        self.a['views']['detail']['rows']=[['a',None]];self.b['views']['detail']['rows']=[['a','0']]
        self.assertEqual(self.compare()['state'],'failed')
    def test_truncated_not_pass(self):
        self.b['truncated']=True;self.assertIsNone(self.compare()['score'])
    def test_different_data_version_not_pass(self):
        self.b['context']['data_version']='different';self.assertEqual(self.compare()['state'],'not_comparable')
    def test_wrong_cpt_receipt_rejected(self):
        self.b['cpt_sha256']='wrong'
        with self.assertRaises(ValueError):self.compare()
    def test_empty_needs_explicit_scenario(self):
        self.a['views']['detail']['rows']=[];self.b['views']['detail']['rows']=[]
        self.assertIsNone(self.compare()['score'])
        self.assertEqual(self.compare(allow_empty=True,empty_reason='Explicit no-match scenario')['score'],100)
    def test_ordered_output(self):
        self.b['views']['detail']['rows'].reverse();self.assertEqual(self.compare(ordered=True)['score'],0)
    def test_floating_values_rejected(self):
        self.b['views']['detail']['rows'][0][1]=10.0
        with self.assertRaises(ValueError):self.compare()
    def test_missing_reference_view_is_unavailable_not_candidate_wrong(self):
        self.a['views']={}
        self.assertIsNone(self.compare()['score'])
        self.assertEqual(self.compare()['state'],'not_comparable')
    def test_row_budget_fails_closed(self):
        with self.assertRaises(ValueError):compare_receipts(self.a,self.b,reference_sha='ref',candidate_sha='candidate',context=self.context,views=[{'id':'detail'}],max_rows=1)
