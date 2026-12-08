import unittest

from report_agent.review.reconcile import compare_decimal, review_gate


class ReconciliationTests(unittest.TestCase):
    def test_decimal_comparison_uses_explicit_tolerance(self):
        check = compare_decimal(
            "outstanding-total", candidate="100.00", independent="100.01",
            tolerance="0.02", execution_refs=("exec:candidate", "exec:probe"),
        )

        self.assertEqual(check.status, "pass")

    def test_decimal_comparison_fails_outside_tolerance(self):
        check = compare_decimal(
            "aging-total", candidate="100.00", independent="99.00",
            tolerance="0.02", execution_refs=("exec:candidate", "exec:probe"),
        )

        self.assertEqual(check.status, "fail")

    def test_missing_or_truncated_values_are_inconclusive(self):
        missing = compare_decimal(
            "population", candidate=None, independent="10", tolerance="0",
            execution_refs=("exec:candidate", "exec:probe"),
        )
        truncated = compare_decimal(
            "population", candidate="10", independent="10", tolerance="0",
            execution_refs=("exec:candidate", "exec:probe"), truncated=True,
        )

        self.assertEqual(missing.status, "inconclusive")
        self.assertEqual(truncated.status, "inconclusive")

    def test_review_gate_requires_every_check_to_pass(self):
        passed = compare_decimal(
            "a", candidate="1", independent="1", tolerance="0",
            execution_refs=("x", "y"),
        )
        failed = compare_decimal(
            "b", candidate="2", independent="1", tolerance="0",
            execution_refs=("x", "y"),
        )
        inconclusive = compare_decimal(
            "c", candidate=None, independent="1", tolerance="0",
            execution_refs=("x", "y"),
        )

        self.assertEqual(review_gate((passed,)), "pass")
        self.assertEqual(review_gate((passed, failed)), "fail")
        self.assertEqual(review_gate((passed, inconclusive)), "inconclusive")


if __name__ == "__main__":
    unittest.main()
