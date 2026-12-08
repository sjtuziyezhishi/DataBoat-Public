"""Deterministic completeness gate for a whole FineReport CPT migration."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Mapping


@dataclass(frozen=True)
class ReportMigrationSummary:
    state: str
    expected_sql_count: int
    generated_sql_count: int
    expected_non_sql_count: int
    observed_non_sql_count: int
    missing_sql_ids: tuple[str, ...]
    missing_non_sql_ids: tuple[str, ...]
    blocked_ids: tuple[str, ...]
    failed_ids: tuple[str, ...]
    parameter_conflicts: tuple[str, ...] = ()
    report_review_passed: bool = False
    source_reference_issues: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return asdict(self)


def aggregate_report(
    *,
    expected_sql_ids,
    expected_non_sql_ids,
    dataset_results: Mapping[str, Mapping],
    observed_non_sql_ids,
    parameter_conflicts=(),
    report_review_passed=False,
    source_reference_issues=(),
) -> ReportMigrationSummary:
    sql_ids = tuple(expected_sql_ids)
    non_sql_ids = tuple(expected_non_sql_ids)
    observed_non_sql = set(observed_non_sql_ids)
    missing_sql = tuple(sorted(set(sql_ids) - set(dataset_results)))
    missing_non_sql = tuple(sorted(set(non_sql_ids) - observed_non_sql))
    blocked = tuple(sorted(
        item_id for item_id in sql_ids
        if dataset_results.get(item_id, {}).get("state") == "blocked"
    ))
    failed = tuple(sorted(
        item_id for item_id in sql_ids
        if dataset_results.get(item_id, {}).get("state") == "failed"
    ))
    generated = sum(
        dataset_results.get(item_id, {}).get("state") == "generated"
        for item_id in sql_ids
    )
    conflicts = tuple(sorted(set(parameter_conflicts)))
    reference_issues = tuple(sorted(set(source_reference_issues)))
    if missing_sql or missing_non_sql or failed or blocked or conflicts or reference_issues:
        state = "blocked"
    elif generated == len(sql_ids) and report_review_passed:
        state = "awaiting_read_only_validation"
    else:
        state = "blocked"
    return ReportMigrationSummary(
        state=state,
        expected_sql_count=len(sql_ids),
        generated_sql_count=generated,
        expected_non_sql_count=len(non_sql_ids),
        observed_non_sql_count=len(observed_non_sql.intersection(non_sql_ids)),
        missing_sql_ids=missing_sql,
        missing_non_sql_ids=missing_non_sql,
        blocked_ids=blocked,
        failed_ids=failed,
        parameter_conflicts=conflicts,
        report_review_passed=bool(report_review_passed),
        source_reference_issues=reference_issues,
    )
