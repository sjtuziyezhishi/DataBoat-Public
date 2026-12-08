from decimal import Decimal
import unittest

from report_agent.review.current_balance import (
    BalancePolicy, M1_MEASURED_CURRENT_BALANCE, reconstruct_current_balance,
    reconcile_current_balance,
)


class CurrentBalanceTests(unittest.TestCase):
    def calculate(self, business_type=0, original="100", debit="30", credit="10", **flags):
        return reconstruct_current_balance(
            M1_MEASURED_CURRENT_BALANCE, business_type=business_type,
            original=original, debit_total=debit, credit_total=credit,
            ledger_complete=flags.get("ledger_complete", True),
            no_application_events=flags.get("no_application_events", False),
        )

    def test_debit_business_types_use_net_applications(self):
        for kind in (0, 2, 4):
            with self.subTest(kind=kind):
                result = self.calculate(kind)
                self.assertEqual(result.status, "calculated")
                self.assertEqual(Decimal(result.amount), Decimal("80"))

    def test_credit_and_temporary_receipt_do_not_deduct_creation_receipt(self):
        for kind in (3, 6):
            with self.subTest(kind=kind):
                result = self.calculate(kind, debit="100", credit="40")
                self.assertEqual(Decimal(result.amount), Decimal("60"))

    def test_explicit_absence_is_different_from_missing_totals(self):
        complete = self.calculate(original="100", debit=None, credit=None, no_application_events=True)
        missing = self.calculate(original="100", debit=None, credit=None)
        self.assertEqual(Decimal(complete.amount), Decimal("100"))
        self.assertEqual(missing.status, "inconclusive")
        self.assertIsNone(missing.amount)

    def test_incomplete_ledger_and_contradictory_absence_are_not_calculated(self):
        self.assertEqual(self.calculate(ledger_complete=False).status, "inconclusive")
        self.assertEqual(self.calculate(no_application_events=True).status, "inconclusive")

    def test_unknown_business_types_are_not_defaulted(self):
        for kind in (1, 9, None, "6", True):
            with self.subTest(kind=kind):
                self.assertEqual(self.calculate(kind).status, "inconclusive")

    def test_missing_nonfinite_or_float_amounts_are_inconclusive(self):
        for value in (None, "NaN", "Infinity", "bad", 0.1):
            with self.subTest(value=value):
                self.assertEqual(self.calculate(original=value).status, "inconclusive")

    def test_decimal_precision_and_negative_values_are_preserved(self):
        value = self.calculate(original="123456789012345678901234567890123456.78", debit="0.01", credit="0.02")
        self.assertEqual(value.amount, "123456789012345678901234567890123456.79")
        self.assertEqual(Decimal(self.calculate(original="10", debit="15", credit="0").amount), Decimal("-5"))

    def test_policy_arithmetic_enters_existing_review_check_contract(self):
        check = reconcile_current_balance(
            "source-current-balance", M1_MEASURED_CURRENT_BALANCE,
            observed_balance="60", business_type=6, original="100",
            debit_total="100", credit_total="40", ledger_complete=True,
            no_application_events=False, execution_refs=("raw", "ledger"),
        )
        self.assertEqual(check.status, "pass")
        self.assertEqual(check.execution_refs, ("raw", "ledger"))
        self.assertIn("not report approval", check.note)

    def test_review_check_does_not_fail_unknown_or_nonfinite_inputs(self):
        for kind, observed in ((9, "60"), (6, "Infinity")):
            with self.subTest(kind=kind, observed=observed):
                check = reconcile_current_balance(
                    "source-current-balance", M1_MEASURED_CURRENT_BALANCE,
                    observed_balance=observed, business_type=kind, original="100",
                    debit_total="100", credit_total="40", ledger_complete=True,
                    no_application_events=False, execution_refs=("raw", "ledger"),
                )
                self.assertEqual(check.status, "inconclusive")

    def test_policy_must_have_disjoint_explicit_integer_types(self):
        with self.assertRaises(ValueError):
            BalancePolicy("invalid", (0, 3), (3, 6))


if __name__ == "__main__":
    unittest.main()
