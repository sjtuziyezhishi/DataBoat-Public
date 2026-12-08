"""Explicit arithmetic for a measured current-book-balance contract.

Calculation is not a business approval, historical reconstruction, or proof of
ledger completeness. The caller supplies a policy and measured ledger bounds.
"""

from dataclasses import dataclass
from decimal import Decimal, DecimalException, localcontext

from .models import ReconciliationCheck
from .reconcile import compare_decimal


@dataclass(frozen=True)
class BalancePolicy:
    policy_id: str
    debit_types: tuple[int, ...]
    credit_account_types: tuple[int, ...]

    def __post_init__(self) -> None:
        debit, credit = tuple(self.debit_types), tuple(self.credit_account_types)
        if (
            not isinstance(self.policy_id, str) or not self.policy_id.strip()
            or not debit or not credit
            or any(type(value) is not int for value in (*debit, *credit))
            or len(set(debit)) != len(debit) or len(set(credit)) != len(credit)
            or set(debit) & set(credit)
        ):
            raise ValueError("explicit disjoint integer business types required")
        object.__setattr__(self, "debit_types", debit)
        object.__setattr__(self, "credit_account_types", credit)


# Measured on the declared M1 population, not a default for other ERP reports.
# BusinessTypeEnum: 0 invoice, 2 debit memo, 4 debit account;
# 3 credit account, 6 temporary receipt. No unobserved types are guessed.
M1_MEASURED_CURRENT_BALANCE = BalancePolicy(
    "m1-measured-current-book-balance-v1", (0, 2, 4), (3, 6),
)


@dataclass(frozen=True)
class BalanceReconstruction:
    policy_id: str
    status: str
    amount: str | None
    rule: str
    note: str


def _decimal(value) -> Decimal | None:
    if not isinstance(value, (str, Decimal, int)) or isinstance(value, bool):
        return None
    try:
        number = Decimal(value)
        if (
            not number.is_finite() or len(number.as_tuple().digits) > 38
            or number.adjusted() > 37 or abs(number.as_tuple().exponent) > 38
        ):
            return None
        return number
    except (DecimalException, ValueError):
        return None


def reconstruct_current_balance(
    policy: BalancePolicy, *, business_type: int | None,
    original, debit_total, credit_total,
    ledger_complete: bool, no_application_events: bool,
) -> BalanceReconstruction:
    """Reconstruct within an explicitly supplied, currently measured policy.

    Null totals become zero only when the executor attests there are no events.
    The caller must validate identities, currencies, statuses and event bounds;
    neither this arithmetic nor a match establishes the original report's intent.
    """
    def unknown(note: str) -> BalanceReconstruction:
        return BalanceReconstruction(policy.policy_id, "inconclusive", None, "", note)

    if type(ledger_complete) is not bool or type(no_application_events) is not bool:
        raise ValueError("explicit boolean ledger evidence flags required")
    if not ledger_complete:
        return unknown("Ledger evidence is incomplete.")
    if type(business_type) is not int or business_type not in (
        *policy.debit_types, *policy.credit_account_types
    ):
        return unknown("Business type is outside the supplied policy.")
    initial = _decimal(original)
    debit, credit = _decimal(debit_total), _decimal(credit_total)
    if initial is None:
        return unknown("Original amount is missing, non-finite or outside the decimal domain.")
    if no_application_events:
        if any(value is not None and _decimal(value) != Decimal(0)
               for value in (debit_total, credit_total)):
            return unknown("No-event evidence contradicts the supplied totals.")
        debit = credit = Decimal(0)
    if debit is None or credit is None:
        return unknown("Application totals are missing or outside the decimal domain.")
    try:
        with localcontext() as context:
            context.prec = 78
            if business_type in policy.debit_types:
                amount, rule = initial - debit + credit, "original-debit+credit"
            else:
                amount, rule = initial - credit, "original-credit"
        if _decimal(amount) is None:
            return unknown("Reconstructed amount exceeds the decimal domain.")
    except DecimalException:
        return unknown("Decimal calculation could not be completed.")
    return BalanceReconstruction(
        policy.policy_id, "calculated", format(amount, "f"), rule,
        "Arithmetic only under the supplied current-balance policy; not business approval.",
    )


def reconcile_current_balance(
    check_id: str, policy: BalancePolicy, *, observed_balance,
    business_type: int | None, original, debit_total, credit_total,
    ledger_complete: bool, no_application_events: bool,
    execution_refs: tuple[str, ...], tolerance: str = "0.01",
) -> ReconciliationCheck:
    """Produce a scoped arithmetic check in the existing independent-review API.

    The observed balance and applications must refer to the same entity and
    currency. Caller-side identity/scope checks remain necessary. This check
    must not stand in for the rest of the report's review or human approval.
    """
    result = reconstruct_current_balance(
        policy, business_type=business_type, original=original,
        debit_total=debit_total, credit_total=credit_total,
        ledger_complete=ledger_complete, no_application_events=no_application_events,
    )
    observed, allowed = _decimal(observed_balance), _decimal(tolerance)
    if allowed is None or allowed < 0:
        raise ValueError("finite non-negative decimal tolerance required")
    if result.status != "calculated" or observed is None:
        return ReconciliationCheck(
            check_id, "inconclusive", "" if observed is None else str(observed),
            result.amount or "", str(allowed), execution_refs,
            result.note if result.status != "calculated" else "Observed balance is missing or non-finite.",
        )
    with localcontext() as context:
        context.prec = 78
        check = compare_decimal(
            check_id, candidate=str(observed), independent=result.amount,
            tolerance=str(allowed), execution_refs=execution_refs,
        )
    return ReconciliationCheck(
        check.check_id, check.status, check.actual, check.expected,
        check.tolerance, check.execution_refs,
        f"{check.note} Scoped arithmetic under {policy.policy_id}; not report approval.",
    )
