import unittest

from report_agent.connectors.fake import FakeQueryConnector
from report_agent.domain.artifacts import IdentifierHypothesis
from report_agent.execution.safety import (
    UnsafeQueryError,
    validate_read_only_sql,
    validate_substantive_report_sql,
    validate_sql_identifiers,
)
from report_agent.execution.service import ExecutionBudget, ExecutionService


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        self.connector = FakeQueryConnector(
            schemas={"mock-u9": {"orders": ["id", "amount"]}},
            canned_results={"SELECT id FROM orders LIMIT 10": [{"id": 1}, {"id": 2}]},
        )
        self.service = ExecutionService(
            connector=self.connector,
            allowed_sources={"mock-u9"},
            budget=ExecutionBudget(max_rows=100, max_timeout_seconds=30),
        )

    def test_fake_connector_contract_and_identity(self):
        self.assertTrue(self.connector.is_mock)
        request = self.service.submit(
            report_id="r1", sql="SELECT id FROM orders LIMIT 10", source="mock-u9"
        )
        self.assertEqual(self.connector.poll(request.execution_id).status, "succeeded")
        self.assertEqual(len(self.connector.fetch_preview(request.execution_id, 1).rows), 1)
        self.assertTrue(
            self.connector.fetch_result_ref(request.execution_id).result_ref.startswith(
                "protected://mock-results/"
            )
        )
        self.assertEqual(self.connector.describe_schema("mock-u9")["orders"], ["id", "amount"])
        self.connector.cancel(request.execution_id)
        self.assertEqual(self.connector.poll(request.execution_id).status, "cancelled")

    def test_physical_identifier_evidence_is_enforced_when_available(self):
        refs = (
            "schema:u9:table:AR_DemoReceivable",
            "schema:u9:column:AR_DemoReceivable.Customer_ID",
        )
        validate_sql_identifiers(
            "SELECT TOP 10 [Customer_ID] FROM [AR_DemoReceivable]", refs
        )
        validate_sql_identifiers("SELECT TOP 10 * FROM [AR_DemoReceivable]", refs)
        with self.assertRaisesRegex(UnsafeQueryError, "table is not authorized"):
            validate_sql_identifiers(
                "SELECT TOP 10 * FROM [UFIDA.U9.AR.DemoReceivable]", refs
            )
        with self.assertRaisesRegex(UnsafeQueryError, "column evidence"):
            validate_sql_identifiers(
                "SELECT TOP 10 [InventedColumn] FROM [AR_DemoReceivable]", refs
            )

    def test_physical_identifier_validation_is_table_scoped_and_fail_closed(self):
        refs = (
            "schema:u9:table:dbo.TableA",
            "schema:u9:table:dbo.TableB",
            "schema:u9:column:dbo.TableA.ID",
        )
        validate_sql_identifiers(
            "SELECT TOP 10 a.[ID] AS total FROM [dbo].[TableA] AS a ORDER BY total",
            refs,
            physical_required=True,
        )
        with self.assertRaisesRegex(UnsafeQueryError, "column evidence"):
            validate_sql_identifiers(
                "SELECT TOP 10 b.[ID] FROM [dbo].[TableB] AS b",
                refs,
                physical_required=True,
            )
        with self.assertRaisesRegex(UnsafeQueryError, "table is not authorized"):
            validate_sql_identifiers(
                "SELECT TOP 10 * FROM [other].[TableA]", refs,
                physical_required=True,
            )
        with self.assertRaisesRegex(UnsafeQueryError, "requires an allowed physical table"):
            validate_sql_identifiers(
                "SELECT TOP 10 * FROM LogicalEntity",
                ("schema:u9:UFIDA.U9.AR.LogicalEntity",),
                physical_required=True,
            )

    def test_physical_identifier_validator_handles_joins_dateparts_and_aliases(self):
        refs = (
            "schema:u9:table:AR_A",
            "schema:u9:table:AR_B",
            "schema:u9:column:AR_A.ID",
            "schema:u9:column:AR_A.DueDate",
            "schema:u9:column:AR_B.A_ID",
        )
        validate_sql_identifiers(
            "SELECT TOP 10 DATEDIFF(day, AR_A.DueDate, AR_A.DueDate) Due "
            "FROM AR_A JOIN AR_B ON AR_A.ID = AR_B.A_ID ORDER BY Due",
            refs,
            physical_required=True,
        )
        validate_sql_identifiers(
            "SELECT TOP 10 DATEDIFF(day, DueDate, GETDATE()) AgingDays, "
            "EOMONTH(DueDate) MonthEnd, CURRENT_TIMESTAMP CheckedAt FROM AR_A",
            refs,
            physical_required=True,
        )
        with self.assertRaisesRegex(UnsafeQueryError, "column evidence"):
            validate_sql_identifiers(
                "SELECT TOP 10 EvilClr(DueDate) FROM AR_A",
                refs,
                physical_required=True,
            )

    def test_physical_identifier_validator_accepts_tsql_cast_and_exists_syntax(self):
        refs = (
            "schema:u9:table:AR_A",
            "schema:u9:table:AR_B",
            "schema:u9:column:AR_A.Amount",
            "schema:u9:column:AR_A.ExchangeRate",
            "schema:u9:column:AR_A.TypeID",
            "schema:u9:column:AR_B.ID",
            "schema:u9:column:AR_B.Code",
        )

        validate_sql_identifiers(
            "SELECT TOP 10 SUM(a.Amount * CAST(a.ExchangeRate AS float)) AS Total "
            "FROM AR_A AS a WHERE EXISTS (SELECT b.ID FROM AR_B AS b "
            "WHERE b.ID = a.TypeID AND b.Code = @type)",
            refs,
            physical_required=True,
        )

    @staticmethod
    def _hypothesis(kind, target):
        return IdentifierHypothesis(
            kind, target, ("schema:u9:logical:receivables",),
            "join_key" if kind == "column" else "dimension", "medium",
            "Closest frozen semantic match.",
            "A wrong identifier can change report membership or totals.",
        )

    def test_declared_hypothesized_columns_are_table_scoped(self):
        refs = ("schema:u9:table:AR_DemoBatch",)
        hypotheses = (
            self._hypothesis("column", "AR_DemoBatch.Customer_ID"),
            self._hypothesis("column", "AR_DemoBatch.Amount"),
        )

        validate_sql_identifiers(
            "SELECT TOP 10 b.Customer_ID, SUM(b.Amount) Total "
            "FROM AR_DemoBatch b GROUP BY b.Customer_ID",
            refs, identifier_hypotheses=hypotheses, physical_required=True,
        )
        with self.assertRaisesRegex(UnsafeQueryError, "column evidence"):
            validate_sql_identifiers(
                "SELECT TOP 10 b.Unknown FROM AR_DemoBatch b",
                refs, identifier_hypotheses=hypotheses, physical_required=True,
            )

    def test_declared_hypothesized_table_and_columns_are_authorized(self):
        hypotheses = (
            self._hypothesis("table", "AR_DemoReceivableDetail"),
            self._hypothesis("column", "AR_DemoReceivableDetail.Amount"),
        )

        validate_sql_identifiers(
            "SELECT TOP 10 SUM(d.Amount) Total FROM AR_DemoReceivableDetail d",
            ("schema:u9:logical:receivables",),
            identifier_hypotheses=hypotheses, physical_required=True,
        )

    def test_hypothesis_does_not_authorize_same_column_on_another_table(self):
        refs = (
            "schema:u9:table:TableA", "schema:u9:table:TableB",
        )
        hypothesis = (self._hypothesis("column", "TableA.Amount"),)

        with self.assertRaisesRegex(UnsafeQueryError, "column evidence"):
            validate_sql_identifiers(
                "SELECT TOP 10 b.Amount FROM TableB b", refs,
                identifier_hypotheses=hypothesis, physical_required=True,
            )

    def test_logical_refs_alone_do_not_authorize_sql_identifiers(self):
        with self.assertRaisesRegex(UnsafeQueryError, "allowed physical table"):
            validate_sql_identifiers(
                "SELECT TOP 10 Amount FROM AR_DemoReceivableDetail",
                ("schema:u9:logical:AR_DemoReceivableDetail",),
                physical_required=True,
            )

    def test_substantive_report_sql_rejects_placeholder_shapes(self):
        placeholders = (
            "SELECT TOP (1000) 1 FROM [AR_DemoBatch] WHERE 1 = 0",
            "SELECT TOP 10 * FROM AR_DemoBatch",
            "SELECT TOP 10 1 AS placeholder FROM AR_DemoBatch",
            "SELECT TOP 10 Customer_ID FROM AR_DemoBatch WHERE (0)=(1)",
        )
        for sql in placeholders:
            with self.subTest(sql=sql), self.assertRaises(UnsafeQueryError):
                validate_substantive_report_sql(sql)

    def test_substantive_report_sql_accepts_real_financial_projection(self):
        validate_substantive_report_sql(
            "SELECT TOP 100 Customer_ID, SUM(Amount) AS ReceivableAmount, "
            "DATEDIFF(day, DueDate, GETDATE()) AS AgingDays "
            "FROM AR_DemoBatch GROUP BY Customer_ID, DueDate"
        )

    def test_rejects_mutation_ddl_and_stacked_statements(self):
        unsafe = [
            "INSERT INTO orders VALUES (1)",
            "UPDATE orders SET amount = 0",
            "DELETE FROM orders",
            "DROP TABLE orders",
            "SELECT 1; SELECT 2",
        ]
        for sql in unsafe:
            with self.assertRaises(UnsafeQueryError):
                self.service.preview("r1", sql, "mock-u9")

    def test_rejects_missing_or_excessive_limit(self):
        with self.assertRaises(UnsafeQueryError):
            self.service.preview("r1", "SELECT id FROM orders", "mock-u9")
        with self.assertRaises(UnsafeQueryError):
            self.service.preview("r1", "SELECT id FROM orders LIMIT 101", "mock-u9")

    def test_tsql_requires_bounded_top_instead_of_limit(self):
        validate_read_only_sql("SELECT TOP 10 id FROM orders", 100, "tsql")
        with self.assertRaises(UnsafeQueryError):
            validate_read_only_sql("SELECT id FROM orders", 100, "tsql")
        with self.assertRaises(UnsafeQueryError):
            validate_read_only_sql("SELECT TOP 101 id FROM orders", 100, "tsql")
        bypasses = [
            "SELECT id FROM huge WHERE id IN (SELECT TOP 10 id FROM small)",
            "SELECT TOP 10 PERCENT id FROM huge",
            "SELECT TOP 10 id FROM huge ORDER BY score WITH TIES",
            "WITH x AS (SELECT id FROM huge) SELECT TOP 10 id FROM x",
            "SELECT TOP 10 id INTO copied_orders FROM orders",
            "SELECT TOP 10 id FROM small UNION ALL SELECT id FROM huge",
            "SELECT TOP (10) /* gap */ PERCENT id FROM huge",
            "SELECT TOP (10.5) PERCENT id FROM huge",
            "SELECT TOP (10.0) PERCENT id FROM huge",
        ]
        for sql in bypasses:
            with self.subTest(sql=sql), self.assertRaises(UnsafeQueryError):
                validate_read_only_sql(sql, 100, "tsql")

        with self.assertRaises(UnsafeQueryError):
            validate_read_only_sql(
                "SELECT id FROM huge WHERE id IN (SELECT id FROM small LIMIT 10)",
                100,
            )

    def test_execution_service_applies_configured_source_dialect(self):
        sql = "SELECT TOP 10 id FROM orders"
        connector = FakeQueryConnector(
            schemas={"mock-u9": {"orders": ["id"]}},
            canned_results={sql: [{"id": 1}]},
        )
        service = ExecutionService(
            connector, {"mock-u9"}, ExecutionBudget(100, 30),
            source_dialects={"mock-u9": "tsql"},
        )
        self.assertEqual(service.preview("r1", sql, "mock-u9").rows, ({"id": 1},))

    def test_rejects_unknown_source_and_excessive_timeout(self):
        with self.assertRaises(UnsafeQueryError):
            self.service.preview("r1", "SELECT 1 LIMIT 1", "prod-u9")
        with self.assertRaises(UnsafeQueryError):
            self.service.submit(
                report_id="r1",
                sql="SELECT 1 LIMIT 1",
                source="mock-u9",
                timeout_seconds=31,
            )

    def test_preview_has_stable_execution_id(self):
        preview = self.service.preview(
            "r1", "SELECT id FROM orders LIMIT 10", "mock-u9", preview_rows=1
        )
        self.assertTrue(preview.execution_id.startswith("mock-exec-"))
        self.assertEqual(preview.rows, ({"id": 1},))

    def test_submission_writes_stable_execution_id_to_audit_events(self):
        class AuditSink:
            def __init__(self):
                self.events = []

            def append_event(self, run_id, event_type, payload):
                self.events.append((run_id, event_type, payload))

        audit = AuditSink()
        service = ExecutionService(
            connector=self.connector,
            allowed_sources={"mock-u9"},
            budget=ExecutionBudget(max_rows=100, max_timeout_seconds=30),
            audit_sink=audit,
        )
        submitted = service.submit(
            report_id="r1",
            sql="SELECT id FROM orders LIMIT 10",
            source="mock-u9",
            run_id="run-1",
        )
        self.assertEqual(
            audit.events,
            [
                (
                    "run-1",
                    "query_submitted",
                    {
                        "execution_id": submitted.execution_id,
                        "report_id": "r1",
                        "source": "mock-u9",
                    },
                )
            ],
        )


if __name__ == "__main__":
    unittest.main()
