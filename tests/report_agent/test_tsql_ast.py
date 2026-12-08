import unittest

from report_agent.domain.artifacts import IdentifierHypothesis
from report_agent.execution.safety import UnsafeQueryError
from report_agent.execution.tsql_ast import (
    validate_tsql_ast,
    validate_tsql_ast_with_timeout,
)


class TSQLASTDependencyTests(unittest.TestCase):
    def test_sqlglot_parses_tsql_derived_table(self):
        import sqlglot

        tree = sqlglot.parse_one(
            "SELECT TOP (10) x.ID FROM (SELECT t.ID FROM dbo.T t) x",
            read="tsql",
        )

        self.assertIsNotNone(tree)


class TSQLASTLineageTests(unittest.TestCase):
    def test_raw_catalog_unicode_and_punctuated_columns_keep_full_identity(self):
        refs=('schema:u9:table:dbo.加工表','schema:u9:column:dbo.加工表.地区',
              'schema:u9:column:dbo.加工表.开票销售额(外币)')
        report=validate_tsql_ast('SELECT TOP (2) p.[地区],p.[开票销售额(外币)] FROM dbo.[加工表] p',refs,max_rows=2)
        self.assertEqual({leaf.column for leaf in report.physical_leaves},{'地区','开票销售额(外币)'})
        with self.assertRaises(UnsafeQueryError):
            validate_tsql_ast('SELECT TOP (2) p.[未知地区] FROM dbo.[加工表] p',refs,max_rows=2)

    def test_unused_unicode_catalog_columns_do_not_crash_validation(self):
        report=validate_tsql_ast('SELECT TOP (1) t.ID FROM dbo.T t',
            ('schema:u9:table:dbo.T','schema:u9:column:dbo.T.ID',
             'schema:u9:column:dbo.Unused.地区'),max_rows=1)
        self.assertEqual(report.physical_tables,('t',))

    def test_unused_table_only_evidence_does_not_break_lineage(self):
        report = validate_tsql_ast(
            "SELECT TOP (10) t.ID FROM dbo.T AS t",
            ("schema:u9:table:T", "schema:u9:table:UnusedEvidenceTable"),
            identifier_hypotheses=(self.hypothesis("T.ID"),),
            max_rows=1000,
        )
        self.assertEqual(report.physical_tables, ("t",))

    def test_count_star_is_allowed_but_projection_star_remains_forbidden(self):
        report = validate_tsql_ast(
            "SELECT TOP (1) COUNT_BIG(*) AS row_count FROM T",
            ("schema:u9:table:T",),
            identifier_hypotheses=(self.hypothesis("T.ID"),),
            max_rows=1,
        )
        self.assertEqual(report.physical_tables, ("t",))
        with self.assertRaisesRegex(UnsafeQueryError, "star"):
            validate_tsql_ast(
                "SELECT TOP (1) * FROM T",
                ("schema:u9:table:T",),
                identifier_hypotheses=(self.hypothesis("T.ID"),),
                max_rows=1,
            )

    def test_star_over_closed_derived_relation_is_allowed(self):
        report = validate_tsql_ast(
            "WITH values_cte AS ("
            "SELECT * FROM (VALUES (1, 2)) AS v(ID, Amount)"
            ") SELECT TOP (1) ID, Amount FROM values_cte",
            ("schema:u9:table:T",),
            identifier_hypotheses=(self.hypothesis("T.ID"),),
            max_rows=1,
        )
        self.assertEqual(report.physical_tables, ())

    @staticmethod
    def hypothesis(target):
        return IdentifierHypothesis(
            "column", target, ("schema:u9:logical:receivables",),
            "join_key", "medium", "Closest frozen semantic match.",
            "A wrong field changes report membership.",
        )

    def test_derived_output_traces_to_authorized_leaf(self):
        report = validate_tsql_ast(
            "SELECT TOP (10) a.ReceivableID FROM "
            "(SELECT r.ReceivableID FROM AR_RecBatch r) a",
            schema_refs=("schema:u9:table:AR_RecBatch",),
            identifier_hypotheses=(self.hypothesis("AR_RecBatch.ReceivableID"),),
            max_rows=1000,
        )

        self.assertEqual(report.outer_row_limit, 10)
        self.assertEqual(report.physical_tables, ("ar_recbatch",))
        self.assertEqual(
            [(leaf.table, leaf.column) for leaf in report.physical_leaves],
            [("ar_recbatch", "receivableid")],
        )
        self.assertIn("a.receivableid", report.derived_outputs)

    def test_derived_output_rejects_unknown_leaf(self):
        with self.assertRaisesRegex(UnsafeQueryError, "unknown"):
            validate_tsql_ast(
                "SELECT TOP 10 a.UnknownField FROM "
                "(SELECT r.UnknownField FROM AR_RecBatch r) a",
                schema_refs=("schema:u9:table:AR_RecBatch",),
                identifier_hypotheses=(self.hypothesis("AR_RecBatch.ReceivableID"),),
                max_rows=1000,
            )

    def test_rejects_star_mutation_and_excessive_limit(self):
        cases = (
            "SELECT TOP 10 * FROM AR_RecBatch",
            "DELETE FROM AR_RecBatch",
            "SELECT TOP 1001 ReceivableID FROM AR_RecBatch",
        )
        for sql in cases:
            with self.subTest(sql=sql), self.assertRaises(UnsafeQueryError):
                validate_tsql_ast(
                    sql,
                    schema_refs=("schema:u9:table:AR_RecBatch",),
                    identifier_hypotheses=(self.hypothesis("AR_RecBatch.ReceivableID"),),
                    max_rows=1000,
                )

    def test_process_bounded_validation_returns_same_lineage(self):
        report = validate_tsql_ast_with_timeout(
            "SELECT TOP 10 r.ReceivableID FROM AR_RecBatch r",
            schema_refs=("schema:u9:table:AR_RecBatch",),
            identifier_hypotheses=(self.hypothesis("AR_RecBatch.ReceivableID"),),
            max_rows=1000,
            timeout_seconds=5,
        )

        self.assertEqual(report.physical_leaves[0].column, "receivableid")


if __name__ == "__main__":
    unittest.main()
