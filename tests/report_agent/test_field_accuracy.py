import copy
import unittest

from report_agent.evaluation.field_accuracy import compare_fields


class FieldAccuracyTests(unittest.TestCase):
    def setUp(self):
        self.context = {'target_id': 'fixture', 'data_version': 'v1', 'parameters': {}}
        self.a = {'cpt_sha256': 'ref', 'context': self.context, 'complete': True, 'truncated': False,
                  'views': {'v': {'columns': [{'name': 'id', 'type': 'text'},
                                              {'name': 'amount', 'type': 'decimal'}],
                                  'rows': [['a', '10'], ['b', '20']]}}}
        self.b = copy.deepcopy(self.a); self.b['cpt_sha256'] = 'candidate'

    def compare(self, keys=('id',)):
        return compare_fields(self.a, self.b, reference_sha='ref', candidate_sha='candidate',
                              context=self.context, views=[{'id': 'v', 'keys': list(keys)}], max_rows=10)

    def test_partial_columns_are_scored_without_all_or_nothing(self):
        self.b['views']['v']['rows'][0][1] = '11'
        r = self.compare()
        self.assertEqual(r['field_accuracy'], 50)
        self.assertEqual(r['cell_accuracy'], 75)
        self.assertEqual(r['value_overlap_accuracy'], 75)
        self.assertEqual(r['evaluation_coverage'], 1)

    def test_swapped_amounts_fail_keyed_comparison(self):
        self.b['views']['v']['rows'] = [['a', '20'], ['b', '10']]
        self.assertEqual(self.compare()['field_accuracy'], 50)
        r = self.compare(keys=())
        self.assertEqual(r['field_accuracy'], 100)
        self.assertEqual(r['views'][0]['comparison_scope'], 'column_multiset_only')
        self.assertIsNone(r['cell_accuracy'])

    def test_missing_field_is_in_denominator(self):
        self.b['views']['v'] = {'columns': [{'name': 'id', 'type': 'text'}], 'rows': [['a'], ['b']]}
        r = self.compare()
        self.assertEqual(r['field_accuracy'], 50)
        self.assertEqual(r['schema_presence_accuracy'], 50)
        self.assertEqual(r['views'][0]['fields'][1]['state'], 'missing')

    def test_extra_rows_and_duplicate_keys_are_not_hidden(self):
        self.b['views']['v']['rows'].append(['c', '30'])
        self.assertEqual(self.compare()['field_accuracy'], 0)
        self.assertAlmostEqual(self.compare()['cell_accuracy'], 100 * 4 / 6)
        self.b['views']['v']['rows'].append(['c', '40'])
        r = self.compare()
        self.assertEqual(r['field_accuracy'], 0)
        self.assertEqual(r['evaluation_coverage'], 1)
        self.assertEqual(r['cell_accuracy'],50)

    def test_duplicate_candidate_key_is_measurably_wrong_but_bad_reference_stays_unscorable(self):
        self.b['views']['v']['rows'].append(['a','10'])
        r=self.compare()
        self.assertEqual(r['field_accuracy'],0)
        self.assertAlmostEqual(r['cell_accuracy'],100*2/3)
        self.a['views']['v']['rows'].append(['a','10'])
        self.assertIsNone(self.compare()['field_accuracy'])

    def test_empty_candidate_is_wrong_but_empty_reference_is_not_proof(self):
        self.b['views']['v']['rows'] = []
        self.assertEqual(self.compare()['field_accuracy'], 0)
        self.a['views']['v']['rows'] = []
        self.assertIsNone(self.compare()['field_accuracy'])

    def test_null_is_not_zero_and_numeric_precision_is_preserved(self):
        self.a['views']['v']['rows'] = [['a', None], ['b', '9007199254740993.01']]
        self.b['views']['v']['rows'] = [['a', '0'], ['b', '9007199254740993.02']]
        self.assertEqual(self.compare()['field_accuracy'], 50)

    def test_registered_empty_scenario_has_no_value_measurements(self):
        self.a['views']['v']['rows'] = []
        self.b['views']['v']['rows'] = []
        for missing_amount in (False, True):
            for keys in (['id'], []):
                with self.subTest(missing_amount=missing_amount, keys=keys):
                    candidate = copy.deepcopy(self.b)
                    if missing_amount:
                        candidate['views']['v']['columns'] = [{'name': 'id', 'type': 'text'}]
                    r = compare_fields(self.a, candidate, reference_sha='ref', candidate_sha='candidate',
                                       context=self.context, max_rows=10,
                                       views=[{'id': 'v', 'keys': keys, 'allow_empty': True,
                                               'empty_reason': 'Registered synthetic empty scenario'}])
                    self.assertEqual(r['schema_presence_accuracy'], 50 if missing_amount else 100)
                    self.assertEqual(r['field_accuracy'], 50 if missing_amount else 100)
                    self.assertIsNone(r['cell_accuracy'])
                    self.assertIsNone(r['value_overlap_accuracy'])
                    for field in r['views'][0]['fields']:
                        self.assertEqual(field['expected_cells'], 0)
                        self.assertIsNone(field['value_accuracy'])

    def test_partial_or_wrong_artifact_has_no_numeric_score(self):
        self.b['truncated'] = True
        self.assertIsNone(self.compare()['field_accuracy'])
        self.b['truncated'] = False; self.b['cpt_sha256'] = 'wrong'
        self.assertIsNone(self.compare()['field_accuracy'])

    def test_one_invalid_column_does_not_erase_other_field_diagnostics(self):
        self.b['views']['v']['rows'][0][1] = 1.5
        r = self.compare()
        self.assertEqual(r['evaluation_coverage'], .5)
        self.assertEqual(r['observed_field_accuracy'], 100)
        self.assertIsNone(r['field_accuracy'])

    def test_no_raw_business_values_in_summary(self):
        r = self.compare()
        self.assertNotIn('9007199254740993', str(r))
        self.assertEqual(r['views'][0]['fields'][0]['matched_cells'], 2)

    def test_missing_reference_view_cannot_report_full_field_coverage(self):
        r=compare_fields(self.a,self.b,reference_sha='ref',candidate_sha='candidate',context=self.context,
                         views=[{'id':'v'},{'id':'missing'}],max_rows=10)
        self.assertIsNone(r['field_accuracy'])
        self.assertIsNone(r['evaluation_coverage'])
        self.assertEqual(r['observed_field_accuracy'],100)

    def test_missing_candidate_key_still_reports_provably_missing_field(self):
        self.b['views']['v']={'columns':[{'name':'amount','type':'decimal'}],'rows':[['10'],['20']]}
        r=self.compare()
        fields={f['name']:f for f in r['views'][0]['fields']}
        self.assertEqual(fields['id']['state'],'missing')
        self.assertEqual(fields['amount']['state'],'not_comparable')
        self.assertEqual(r['evaluated_fields'],1)
        self.assertIsNone(r['field_accuracy'])

    def test_all_missing_fields_cannot_create_perfect_cell_scores(self):
        self.a['views']['v']={'columns':[{'name':'id','type':'integer'}],'rows':[[1]]}
        self.b['views']['v']={'columns':[{'name':'other','type':'integer'}],'rows':[[1]]}
        r=self.compare()
        self.assertEqual(r['field_accuracy'],0)
        self.assertIsNone(r['cell_accuracy'])
        self.assertIsNone(r['value_overlap_accuracy'])


if __name__ == '__main__': unittest.main()
