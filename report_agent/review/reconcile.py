"""Deterministic comparisons over bounded execution summaries."""

from decimal import Decimal, InvalidOperation

from .models import ReconciliationCheck, ReviewPackage


def compare_decimal(
    check_id: str,
    *,
    candidate: str | None,
    independent: str | None,
    tolerance: str,
    execution_refs: tuple[str, ...],
    truncated: bool = False,
) -> ReconciliationCheck:
    if truncated or candidate is None or independent is None:
        return ReconciliationCheck(
            check_id, "inconclusive", candidate or "", independent or "",
            tolerance, execution_refs,
            "Comparison is incomplete because a bounded result is missing or truncated.",
        )
    try:
        candidate_value = Decimal(candidate)
        independent_value = Decimal(independent)
        allowed = Decimal(tolerance)
    except InvalidOperation:
        return ReconciliationCheck(
            check_id, "inconclusive", candidate, independent, tolerance,
            execution_refs, "Comparison contains a non-decimal value.",
        )
    if allowed < 0:
        raise ValueError("tolerance must be non-negative")
    difference = abs(candidate_value - independent_value)
    status = "pass" if difference <= allowed else "fail"
    return ReconciliationCheck(
        check_id, status, str(candidate_value), str(independent_value), str(allowed),
        execution_refs,
        f"Absolute difference {difference} is "
        f"{'within' if status == 'pass' else 'outside'} tolerance {allowed}.",
    )


def review_gate(checks: tuple[ReconciliationCheck, ...]) -> str:
    if not checks:
        return "inconclusive"
    if any(item.status == "fail" for item in checks):
        return "fail"
    if any(item.status != "pass" for item in checks):
        return "inconclusive"
    return "pass"


def delivery_handoff(checks, candidate_execution, reviewer_verdict):
    """Keep available-data handoff separate from full business approval.

    Missing evidence is a question, not a contradiction. Demonstrated failed
    checks cannot be hidden by an optimistic model verdict.
    """
    checks = tuple(checks)
    if any(item.get("status") not in {"pass", "fail", "inconclusive"} for item in checks):
        raise ValueError("review check status is invalid")
    passed = [item["check_id"] for item in checks if item.get("check_id") and item["status"] == "pass"]
    pending = [item["check_id"] for item in checks if item.get("check_id") and item["status"] == "inconclusive"]
    failed = [item["check_id"] for item in checks if item.get("check_id") and item["status"] == "fail"]
    has_failure = any(item["status"] == "fail" for item in checks)
    has_unknown = any(item["status"] == "inconclusive" for item in checks)
    if candidate_execution.get("status") != "succeeded" or candidate_execution.get("truncated"):
        status = "execution_required"
    elif has_failure or reviewer_verdict == "fail":
        status = "repair_required"
    elif has_unknown or reviewer_verdict != "pass" or not checks:
        status = "ready_for_human_review_with_questions"
    else:
        status = "ready_for_human_review"
    return {
        "status": status,
        "passed_check_ids": passed,
        "pending_check_ids": pending,
        "failed_check_ids": failed,
        "automatic_approval": False,
    }


def execution_receipts_complete(package: ReviewPackage) -> bool:
    """Check receipt coverage, not business correctness or independence of SQL.

    Failed, missing or truncated execution evidence is incomplete; it does not
    establish that the candidate's business result is wrong.
    """
    executions = (package.candidate_execution, *package.probe_executions)
    execution_ids = [item.execution_id for item in executions]
    if len(execution_ids) != len(set(execution_ids)):
        return False
    if any(item.status != "succeeded" or item.truncated for item in executions):
        return False
    planned_ids = {probe.probe_id for probe in package.review_plan.probes}
    observed_ids = [item.probe_id for item in package.probe_executions]
    if len(observed_ids) != len(set(observed_ids)) or set(observed_ids) != planned_ids:
        return False
    known_ids = set(execution_ids)
    return all(set(check.execution_refs) <= known_ids for check in package.checks)
