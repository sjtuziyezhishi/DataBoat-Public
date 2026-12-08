import unittest
from report_agent.evaluation.result_types import infer_output_types

CATALOG=[{'TABLE_SCHEMA':'dbo','TABLE_NAME':'orders','COLUMN_NAME':'Code','DATA_TYPE':'nvarchar'},
         {'TABLE_SCHEMA':'dbo','TABLE_NAME':'orders','COLUMN_NAME':'Amount','DATA_TYPE':'decimal'},
         {'TABLE_SCHEMA':'dbo','TABLE_NAME':'orders','COLUMN_NAME':'When','DATA_TYPE':'date'}]

class TypeInferenceTests(unittest.TestCase):
    def test_derived_relation_keeps_source_types_and_pending_null_type(self):
        sql='SELECT TOP 10 s.Code AS Code, s.Amount AS Amount, CAST(NULL AS nvarchar(max)) AS Pending FROM (SELECT TOP 10 Code, Amount FROM dbo.orders) s'
        self.assertEqual(infer_output_types(sql,CATALOG),[{'name':'Code','type':'text'},{'name':'Amount','type':'decimal'},{'name':'Pending','type':'text'}])

    def test_cte_scope_and_date_are_supported(self):
        sql='WITH c AS (SELECT TOP 10 [When] AS Day FROM dbo.orders) SELECT TOP 10 Day AS ShipDate FROM c'
        self.assertEqual(infer_output_types(sql,CATALOG),[{'name':'ShipDate','type':'date'}])

    def test_unknown_fields_and_float_are_not_guessed(self):
        for sql in ['SELECT TOP 10 Missing AS x FROM dbo.orders','SELECT TOP 10 CAST(Amount AS float) AS x FROM dbo.orders']:
            with self.assertRaises(ValueError):infer_output_types(sql,CATALOG)

    def test_tsql_isnull_uses_first_argument_not_coalesce_precedence(self):
        catalog=CATALOG+[{'TABLE_SCHEMA':'dbo','TABLE_NAME':'orders','COLUMN_NAME':'i','DATA_TYPE':'int'}]
        sql='SELECT TOP 10 ISNULL(i,Amount) AS First, ISNULL(NULL,Amount) AS Replacement, ISNULL(NULL,NULL) AS Both FROM dbo.orders'
        self.assertEqual(infer_output_types(sql,catalog),[{'name':'First','type':'integer'},{'name':'Replacement','type':'decimal'},{'name':'Both','type':'integer'}])
        nested='SELECT TOP 10 ISNULL(ISNULL(i,Amount),Amount) AS Nested FROM dbo.orders'
        self.assertEqual(infer_output_types(nested,catalog),[{'name':'Nested','type':'integer'}])

    def test_explicit_convert_date_unicode_case_and_rank_types(self):
        sql="""SELECT CONVERT(date,o.[When]) AS Day,
            CASE WHEN o.Code=N'pending' THEN N'待处理' ELSE N'Complete' END AS Label,
            ROW_NUMBER() OVER(ORDER BY MAX(o.Amount)) AS Rank
            FROM dbo.orders o GROUP BY o.[When],o.Code"""
        self.assertEqual(infer_output_types(sql,CATALOG),[
            {'name':'Day','type':'date'},{'name':'Label','type':'text'},{'name':'Rank','type':'integer'}])

    def test_new_tsql_types_propagate_through_cte_and_derived_scopes(self):
        sql="""WITH c AS (SELECT CONVERT(date,[When]) AS Day,
            CASE Code WHEN N'a' THEN N'甲' WHEN N'b' THEN N'乙' ELSE N'Other' END AS Label,
            ROW_NUMBER() OVER(ORDER BY Amount) AS Rank FROM dbo.orders)
            SELECT s.Day AS Day,s.Label AS Label,ISNULL(s.Rank,Amount) AS Rank
            FROM (SELECT Day,Label,Rank FROM c) s CROSS JOIN dbo.orders o"""
        self.assertEqual(infer_output_types(sql,CATALOG),[
            {'name':'Day','type':'date'},{'name':'Label','type':'text'},{'name':'Rank','type':'integer'}])

    def test_known_output_functions_do_not_hide_unknown_fields_or_float(self):
        for sql in [
            'SELECT CONVERT(date,Missing) AS Day FROM dbo.orders',
            'SELECT ROW_NUMBER() OVER(ORDER BY Missing) AS Rank FROM dbo.orders',
            "SELECT CASE WHEN Code=N'a' THEN CAST(Amount AS float) ELSE NULL END AS Value FROM dbo.orders"]:
            with self.assertRaises(ValueError):infer_output_types(sql,CATALOG)
