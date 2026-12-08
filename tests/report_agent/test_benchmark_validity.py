import copy
import unittest

from report_agent.evaluation.benchmark_validity import check_reference_controls, assess_benchmark_readiness, parameter_fingerprint


class ReferenceControlTests(unittest.TestCase):
    def receipt(self):
        return {'cpt_sha256':'reference','complete':True,'truncated':False,'context':{
            'target_id':'fixture','data_version':'frozen','parameters':{'id':'A'}},
            'views':{'v':{'columns':[{'name':'id','type':'text'},{'name':'value','type':'integer'}],
                          'rows':[['A',1],['B',2]]}}}

    def test_identity_passes_but_bad_results_fail_without_db_calls(self):
        r=self.receipt();original=copy.deepcopy(r)
        checked=check_reference_controls(r,views=[{'id':'v'}],max_rows=20)
        self.assertTrue(checked['passed'])
        self.assertTrue(checked['self_equivalence'])
        self.assertTrue(all(c['detected'] for c in checked['negative_controls']))
        self.assertEqual(r,original)
        self.assertEqual(checked['database_calls'],0)

    def test_empty_or_incomplete_receipts_do_not_establish_a_working_benchmark(self):
        for empty,truncated in [(True,False),(False,True)]:
            r=self.receipt();r['truncated']=truncated
            if empty:r['views']['v']['rows']=[]
            self.assertFalse(check_reference_controls(r,views=[{'id':'v'}])['passed'])

    def test_duplicate_multiplicities_must_be_tested(self):
        r=self.receipt();r['views']['v']['rows']=[['A',1],['A',1]]
        checked=check_reference_controls(r,views=[{'id':'v'}])
        self.assertTrue(checked['passed'])
        self.assertIn('duplicate_row',{c['kind'] for c in checked['negative_controls']})

    def test_single_column_controls_are_valid_and_snapshot_changes_are_not_new_parameters(self):
        r=self.receipt();r['views']['v']={'columns':[{'name':'id','type':'text'}],'rows':[['A']]}
        self.assertTrue(check_reference_controls(r,views=[{'id':'v'}])['passed'])
        a=r['context'];b={**a,'data_version':'another-read'}
        self.assertEqual(parameter_fingerprint(a),parameter_fingerprint(b))


class BenchmarkReadinessTests(unittest.TestCase):
    def case(self):
        return {'case_id':'one','family_id':'labels','scope_complete':True,'baseline_preserved':True,
            'reference_semantics_reviewed':True,'scenarios':[
                {'id':'a','parameter_fingerprint':'A','positive_rows':1,'controls_passed':True,'reference_stable':True},
                {'id':'b','parameter_fingerprint':'B','positive_rows':1,'controls_passed':True,'reference_stable':True}]}

    def test_one_parameter_is_not_multi_scenario_coverage(self):
        c=self.case();c['scenarios'][1]['parameter_fingerprint']='A'
        result=assess_benchmark_readiness([c])
        self.assertFalse(result['technical_ready'])
        self.assertIn('insufficient_distinct_positive_scenarios',result['cases'][0]['blockers'])

    def test_unknown_scope_or_changed_baseline_cannot_be_hidden_by_full_scores(self):
        c=self.case();c.update(scope_complete=False,baseline_preserved=False)
        self.assertFalse(assess_benchmark_readiness([c])['technical_ready'])

    def test_related_reports_do_not_count_as_independent_families(self):
        a=self.case();b=copy.deepcopy(a);b['case_id']='two'
        result=assess_benchmark_readiness([a,b])
        self.assertEqual(result['case_count'],2)
        self.assertEqual(result['family_count'],1)
        self.assertFalse(result['heldout_generalization_established'])

    def test_semantic_unknown_is_separate_from_technical_readiness(self):
        c=self.case();c['reference_semantics_reviewed']=False
        result=assess_benchmark_readiness([c])
        self.assertTrue(result['technical_ready'])
        self.assertFalse(result['ready_for_claimed_business_accuracy'])

    def test_truly_parameterless_source_is_not_forced_to_invent_parameters(self):
        c=self.case();c['scenarios']=c['scenarios'][:1]
        c.update(parameterless_source_verified=True)
        self.assertTrue(assess_benchmark_readiness([c])['technical_ready'])
        self.assertEqual(assess_benchmark_readiness([c])['cases'][0]['coverage_policy'],
                         'verified_parameterless_fixed_query')

    def test_semantic_label_without_chain_mapping_cannot_claim_migration_accuracy(self):
        c = self.case()
        result = assess_benchmark_readiness([c])
        self.assertTrue(result['technical_ready'])
        self.assertFalse(result['ready_for_claimed_business_accuracy'])
        self.assertIn('migration_chain_alignment_unverified', result['cases'][0]['business_blockers'])
        c['migration_chain_contract_complete'] = True
        self.assertTrue(assess_benchmark_readiness([c])['ready_for_claimed_business_accuracy'])


if __name__=='__main__':unittest.main()
