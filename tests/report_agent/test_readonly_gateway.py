import unittest

from report_agent.connectors.sqlserver_readonly import (
    SQLServerReadonlyConfig,
    SQLServerReadonlyConnector,
    bind_named_parameters,
)


class ReadonlyGatewayTests(unittest.TestCase):
    def test_configuration_requires_review_identity_and_redacts_password(self):
        config = SQLServerReadonlyConfig.from_env({
            "U9_REVIEW_HOST": "192.0.2.10",
            "U9_REVIEW_DATABASE": "warehouse",
            "U9_REVIEW_USER": "reviewer",
            "U9_REVIEW_PASSWORD": "secret-value",
            "U9_REVIEW_DRIVER": "ODBC Driver 18 for SQL Server",
        })

        connection_string = config.connection_string()
        self.assertIn("ApplicationIntent=ReadOnly", connection_string)
        self.assertIn("Encrypt=yes", connection_string)
        self.assertNotIn("secret-value", repr(config))

    def test_configuration_rejects_missing_fields(self):
        with self.assertRaisesRegex(ValueError, "U9_REVIEW_DATABASE"):
            SQLServerReadonlyConfig.from_env({
                "U9_REVIEW_HOST": "192.0.2.10",
                "U9_REVIEW_USER": "reviewer",
                "U9_REVIEW_PASSWORD": "secret-value",
            })

    def test_named_parameters_are_bound_without_literal_interpolation(self):
        sql, values = bind_named_parameters(
            "SELECT TOP 10 ID FROM T WHERE D <= @dates "
            "AND (@type IS NULL OR TypeCode = @type)",
            {"dates": "2026-10-01", "type": None},
        )

        self.assertEqual(sql.count("?"), 3)
        self.assertEqual(values, ("2026-10-01", None, None))
        self.assertNotIn("2026-10-01", sql)

    def test_named_parameters_reject_missing_or_unused_values(self):
        with self.assertRaisesRegex(ValueError, "missing"):
            bind_named_parameters("SELECT TOP 1 ID FROM T WHERE D=@dates", {})
        with self.assertRaisesRegex(ValueError, "unused"):
            bind_named_parameters("SELECT TOP 1 ID FROM T", {"dates": "2026-10-01"})

    def test_named_parameters_can_ignore_unreferenced_frozen_parameters(self):
        sql, values = bind_named_parameters(
            "SELECT TOP 1 ID FROM T WHERE D <= @dates",
            {"dates": "2026-10-01", "cinvtype": ""},
            reject_unused=False,
        )
        self.assertEqual(values, ("2026-10-01",))
        self.assertNotIn("@dates", sql)

    def test_connector_executes_bound_select_and_returns_protected_reference(self):
        class Cursor:
            description = (("ID",),)

            def __init__(self):
                self.executed = None

            def execute(self, sql, *parameters):
                self.executed = (sql, parameters)
                return self

            def fetchmany(self, _limit):
                return [(7,)]

            def fetchone(self):
                return (0,0,0,0)

        class Connection:
            def __init__(self):
                self.cursor_value = Cursor()

            def cursor(self):
                return self.cursor_value

            def close(self):
                pass

        connection = Connection()
        connect_calls = []

        def connect(connection_string, **kwargs):
            connect_calls.append((connection_string, kwargs))
            return connection

        config = SQLServerReadonlyConfig(
            "192.0.2.10", "warehouse", "reviewer", "secret-value"
        )
        connector = SQLServerReadonlyConnector(config, connect=connect, max_rows=10)

        submitted = connector.submit(
            "SELECT TOP 10 ID FROM T WHERE D <= ?", "u9-review", 5,
            ("2026-10-01",),
        )

        self.assertEqual(connection.cursor_value.executed[1], ("2026-10-01",))
        self.assertEqual(connector.poll(submitted.execution_id).status, "succeeded")
        self.assertEqual(connector.fetch_preview(submitted.execution_id, 1).rows[0]["ID"], 7)
        self.assertTrue(
            connector.fetch_result_ref(submitted.execution_id).result_ref.startswith(
                "protected://u9-review/"
            )
        )
        self.assertIn("ApplicationIntent=ReadOnly", connect_calls[0][0])


if __name__ == "__main__":
    unittest.main()
