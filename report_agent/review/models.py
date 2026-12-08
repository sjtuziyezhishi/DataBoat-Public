"""Immutable public artifacts for independent report verification."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from typing import Any, Mapping

from report_agent.domain.validation import require_non_negative, require_text, tuple_of_text


class ReviewArtifact:
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ReviewProbe(ReviewArtifact):
    probe_id: str
    claim: str
    sql: str
    evidence_refs: tuple[str, ...]
    comparison: str
    max_rows: int
    timeout_seconds: int

    def __post_init__(self) -> None:
        for value, name in (
            (self.probe_id, "probe_id"), (self.claim, "claim"),
            (self.sql, "sql"), (self.comparison, "comparison"),
        ):
            require_text(value, name)
        refs = tuple_of_text(self.evidence_refs, "evidence_refs")
        if not refs:
            raise ValueError("evidence_refs must not be empty")
        object.__setattr__(self, "evidence_refs", refs)
        if self.max_rows < 1 or self.timeout_seconds < 1:
            raise ValueError("probe bounds must be positive")


@dataclass(frozen=True)
class ReviewPlan(ReviewArtifact):
    report_id: str
    probes: tuple[ReviewProbe, ...]
    source: str

    def __post_init__(self) -> None:
        require_text(self.report_id, "report_id")
        require_text(self.source, "source")
        probes = tuple(self.probes)
        if not probes or not all(isinstance(item, ReviewProbe) for item in probes):
            raise ValueError("probes must contain ReviewProbe values")
        ids = [item.probe_id for item in probes]
        if len(ids) != len(set(ids)):
            raise ValueError("probe IDs must be unique")
        object.__setattr__(self, "probes", probes)


@dataclass(frozen=True)
class ExecutionSummary(ReviewArtifact):
    execution_id: str
    probe_id: str
    status: str
    row_count: int
    truncated: bool
    columns: tuple[str, ...]
    aggregates: Mapping[str, str]
    result_ref: str
    sql_sha256: str

    def __post_init__(self) -> None:
        for value, name in (
            (self.execution_id, "execution_id"), (self.probe_id, "probe_id"),
            (self.status, "status"), (self.result_ref, "result_ref"),
            (self.sql_sha256, "sql_sha256"),
        ):
            require_text(value, name)
        require_non_negative(self.row_count, "row_count")
        object.__setattr__(self, "columns", tuple_of_text(self.columns, "columns"))
        object.__setattr__(self, "aggregates", dict(self.aggregates))
        if not self.result_ref.startswith("protected://"):
            raise ValueError("result_ref must be a protected reference")


@dataclass(frozen=True)
class ReconciliationCheck(ReviewArtifact):
    check_id: str
    status: str
    actual: str
    expected: str
    tolerance: str
    execution_refs: tuple[str, ...]
    note: str

    def __post_init__(self) -> None:
        require_text(self.check_id, "check_id")
        if self.status not in {"pass", "fail", "inconclusive"}:
            raise ValueError("check status must be pass, fail, or inconclusive")
        refs = tuple_of_text(self.execution_refs, "execution_refs")
        if not refs:
            raise ValueError("execution_refs must not be empty")
        object.__setattr__(self, "execution_refs", refs)
        require_text(self.note, "note")


@dataclass(frozen=True)
class ReviewPackage(ReviewArtifact):
    report_id: str
    candidate_hash: str
    lineage_report: Mapping[str, Any]
    candidate_execution: ExecutionSummary
    review_plan: ReviewPlan
    probe_executions: tuple[ExecutionSummary, ...]
    checks: tuple[ReconciliationCheck, ...]
    package_hash: str

    @classmethod
    def build(
        cls,
        report_id: str,
        candidate_hash: str,
        lineage_report: Mapping[str, Any],
        candidate_execution: ExecutionSummary,
        review_plan: ReviewPlan,
        probe_executions: tuple[ExecutionSummary, ...],
        checks: tuple[ReconciliationCheck, ...],
    ) -> "ReviewPackage":
        payload = {
            "report_id": report_id,
            "candidate_hash": candidate_hash,
            "lineage_report": dict(lineage_report),
            "candidate_execution": candidate_execution.to_dict(),
            "review_plan": review_plan.to_dict(),
            "probe_executions": [item.to_dict() for item in probe_executions],
            "checks": [item.to_dict() for item in checks],
        }
        digest = hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            .encode("utf-8")
        ).hexdigest()
        return cls(
            report_id, candidate_hash, dict(lineage_report), candidate_execution,
            review_plan, tuple(probe_executions), tuple(checks), digest,
        )

    def __post_init__(self) -> None:
        require_text(self.report_id, "report_id")
        require_text(self.candidate_hash, "candidate_hash")
        require_text(self.package_hash, "package_hash")
        object.__setattr__(self, "lineage_report", dict(self.lineage_report))
        object.__setattr__(self, "probe_executions", tuple(self.probe_executions))
        object.__setattr__(self, "checks", tuple(self.checks))
