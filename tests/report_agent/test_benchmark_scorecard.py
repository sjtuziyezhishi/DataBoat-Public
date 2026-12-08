import copy
import unittest

from report_agent.evaluation.field_accuracy import compare_fields
from report_agent.evaluation.result_job import attach_primary_field_score
from report_agent.evaluation.field_scope_audit import audit_field_scope
from report_agent.evaluation.catalog_report import summarize_catalog


class ScorecardTests(unittest.TestCase):
    def test_primary_score_preserves_actual_metric_version(self):
        result = self.compare([['a',1],['a',2]], keys=['id'])
        self.assertEqual(result['field_score']['metric_version'],
                         result['field_metrics']['metric_version'])
        self.assertEqual(result['field_score']['metric_version'],
                         'field-accuracy-v2-keyed-multiset')

    def compare(self, rows, keys=()):
        ctx={'target_id':'fixture','data_version':'frozen','parameters':{}}
        ref={'cpt_sha256':'r','context':ctx,'complete':True,'truncated':False,
             'views':{'v':{'columns':[{'name':'id','type':'text'},{'name':'amount','type':'integer'}],
                           'rows':[['a',1],['b',2]]}}}
        candidate=copy.deepcopy(ref);candidate['cpt_sha256']='c';candidate['views']['v']['rows']=rows
        fields=compare_fields(ref,candidate,reference_sha='r',candidate_sha='c',context=ctx,
                              views=[{'id':'v','keys':list(keys)}])
        return attach_primary_field_score({'field_metrics':fields,'field_accuracy':fields['field_accuracy'],'score':0})

    def test_strict_zero_keeps_nonzero_value_overlap_and_counts(self):
        r=self.compare([['a',1]])
        self.assertEqual(r['primary_metric'],'value_overlap_accuracy')
        self.assertEqual(r['primary_score'],50)
        self.assertEqual(r['field_accuracy'],0)
        card=r['scorecard']
        self.assertEqual(card['value_overlap_accuracy'],50)
        self.assertEqual((card['matched_values'],card['compared_values']),(2,4))
        self.assertIsNone(card['keyed_cell_accuracy'])
        self.assertFalse(card['record_association_verified'])

    def test_swapped_values_not_mislabeled_cell_correctness(self):
        r=self.compare([['a',2],['b',1]])['scorecard']
        self.assertEqual(r['value_overlap_accuracy'],100)
        self.assertIsNone(r['keyed_cell_accuracy'])
        keyed=self.compare([['a',2],['b',1]],keys=['id'])['scorecard']
        self.assertEqual(keyed['keyed_cell_accuracy'],50)

    def test_empty_candidate_is_still_genuinely_zero(self):
        r=self.compare([])['scorecard']
        self.assertEqual(r['value_overlap_accuracy'],0)

    def test_extra_rows_reduce_primary_partial_credit(self):
        r=self.compare([['a',1],['b',2],['c',3]])
        self.assertAlmostEqual(r['primary_score'],100*4/6)
        self.assertEqual(r['field_accuracy'],0)

    def test_primary_respects_registered_business_keys(self):
        r=self.compare([['a',2],['b',1]],keys=['id'])
        self.assertEqual(r['primary_score'],50)
        self.assertEqual(r['scorecard']['association_policy'],'unique_business_key')

    def test_execution_failure_retains_unknown_primary(self):
        r=attach_primary_field_score({'state':'execution_failed','field_accuracy':None})
        self.assertEqual(r['primary_metric'],'value_overlap_accuracy')
        self.assertIsNone(r['primary_score'])

    def test_unavailable_execution_is_not_invented_zero(self):
        r=attach_primary_field_score({'state':'execution_failed','field_accuracy':None})['scorecard']
        self.assertIsNone(r['value_overlap_accuracy'])
        self.assertIsNone(r['compared_values'])

    def test_partial_measurements_no_full_score(self):
        fields={'expected_fields':2,'expected_field_denominator_complete':True,'evaluated_fields':1,
                'evaluation_coverage':.5,'views':[{'id':'v','comparison_scope':'column_multiset_only',
                  'fields':[{'name':'a','state':'correct','matched_cells':2,'expected_cells':2},
                            {'name':'b','state':'not_comparable','matched_cells':None,'expected_cells':None}]}]}
        r=attach_primary_field_score({'field_metrics':fields,'field_accuracy':None})['scorecard']
        self.assertIsNone(r['value_overlap_accuracy'])
        self.assertEqual(r['observed_value_overlap_accuracy'],100)

    def test_catalog_surfaces_partial_values_without_changing_strict_score(self):
        evaluation=self.compare([['a',1]])
        report=summarize_catalog({'cases':[{'case_id':'case','evaluation':evaluation}]})
        self.assertEqual(report['cases'][0]['field_accuracy'],0)
        self.assertEqual(report['cases'][0]['value_overlap_accuracy'],50)
        self.assertIsNone(report['cases'][0]['keyed_cell_accuracy'])


class FieldScopeAuditTests(unittest.TestCase):
    def audit(self,**kw):
        defaults=dict(reference_fields={'v':['id','amount','unused']},required_fields={'v':['id','amount']},
            scored_fields={'v':['id','amount']},exclusions=[{'dataset':'v','field':'unused',
                'reason':'unused_projection','proof_refs':['template-audit:sha']}],unresolved_dependencies=[])
        defaults.update(kw);return audit_field_scope(**defaults)

    def test_required_fields_cannot_be_removed_by_an_exclusion(self):
        r=self.audit(scored_fields={'v':['id']},exclusions=[{'dataset':'v','field':'amount',
                    'reason':'unused_projection','proof_refs':['claim']},{'dataset':'v','field':'unused',
                    'reason':'unused_projection','proof_refs':['claim']}])
        self.assertFalse(r['scope_complete'])
        self.assertIn({'dataset':'v','field':'amount'},r['missing_required_fields'])

    def test_all_reference_fields_accounted_and_counts_visible(self):
        r=self.audit()
        self.assertEqual((r['reference_field_count'],r['required_field_count'],r['scored_field_count']),(3,2,2))
        self.assertTrue(r['scope_complete'])
        self.assertFalse(r['business_validated'])

    def test_missing_exclusion_or_dependency_closure_blocks_completeness(self):
        self.assertFalse(self.audit(exclusions=[])['scope_complete'])
        self.assertFalse(self.audit(unresolved_dependencies=['dynamic formula'])['scope_complete'])
        self.assertFalse(self.audit(exclusions=[{'dataset':'v','field':'unused','reason':'easy'}])['scope_complete'])

    def test_unknown_scoring_field_and_duplicate_are_rejected(self):
        with self.assertRaises(ValueError):self.audit(scored_fields={'v':['id','unknown']})
        with self.assertRaises(ValueError):self.audit(scored_fields={'v':['id','id']})


if __name__=='__main__':unittest.main()
