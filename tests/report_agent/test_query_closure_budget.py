import unittest
from report_agent.evaluation.query_closure_budget import audit_query_closure_budget

class ClosureBudgetTests(unittest.TestCase):
    def test_omitted_policy_keeps_the_historical_limits_instead_of_disabling_checks(self):
        resources=[{'database':'D','schema':'dbo','table':'t'+str(n),
                    'columns':[{'name':'id'}]} for n in range(21)]
        names=[['D','dbo','t'+str(n)] for n in range(21)]
        with self.assertRaises(ValueError):audit_query_closure_budget(resources,names,None)
        good=audit_query_closure_budget(resources[:1],names[:1],None)
        self.assertEqual(good['table_budget'],20)
        self.assertEqual(good['max_schema_records'],5000)

    def test_counts_full_interfaces_not_selected_columns(self):
        resources=[{'database':'D','schema':'dbo','table':'T','columns':[{'name':str(n)} for n in range(6)]}]
        with self.assertRaises(ValueError):audit_query_closure_budget(resources,[['d','dbo','t']],{'table_budget':1,'max_schema_records':5})
        result=audit_query_closure_budget(resources,[['d','dbo','t']],{'table_budget':1,'max_schema_records':6})
        self.assertEqual(result['schema_records'],6)
        with self.assertRaises(ValueError):audit_query_closure_budget(resources,[['d','dbo','missing']],{'table_budget':1,'max_schema_records':6})
        with self.assertRaises(ValueError):audit_query_closure_budget(resources,[['d','dbo','t']],{'table_budget':21,'max_schema_records':6000})
