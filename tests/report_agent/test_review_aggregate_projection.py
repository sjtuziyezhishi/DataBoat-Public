import unittest
from report_agent.review.aggregates import project_grouped_aggregates


class AggregateProjectionTests(unittest.TestCase):
    def test_keeps_each_currency_group_without_combining_units(self):
        sql = "SELECT TOP (10) currency, SUM(amount) AS balance, COUNT(*) AS rows FROM T GROUP BY currency"
        result = project_grouped_aggregates(sql, [
            {"currency": "USD", "balance": "12.50", "rows": 2},
            {"currency": "EUR", "balance": "8.00", "rows": 1},
        ])
        self.assertEqual(len(result), 4)
        self.assertEqual(result['group={"currency":"USD"};metric=balance'], "12.50")
        self.assertEqual(result['group={"currency":"EUR"};metric=balance'], "8.00")

    def test_raw_business_rows_and_unexpected_columns_are_rejected(self):
        with self.assertRaises(ValueError):
            project_grouped_aggregates("SELECT TOP (10) customer, amount FROM T", [{"customer": "raw", "amount": 1}])
        with self.assertRaises(ValueError):
            project_grouped_aggregates("SELECT currency, SUM(amount) AS balance FROM T GROUP BY currency", [{"currency": "USD", "balance": 1, "customer": "not projected"}])

    def test_duplicate_groups_and_nonfinite_metrics_cannot_disappear_silently(self):
        sql = "SELECT currency, SUM(amount) AS balance FROM T GROUP BY currency"
        with self.assertRaises(ValueError):
            project_grouped_aggregates(sql, [{"currency": "USD", "balance": 1}, {"currency": "USD", "balance": 2}])
        with self.assertRaises(ValueError):
            project_grouped_aggregates(sql, [{"currency": "USD", "balance": "NaN"}])


if __name__ == "__main__":
    unittest.main()
