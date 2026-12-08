"""Validated execution facade; connectors never receive unchecked SQL."""

from dataclasses import dataclass
from typing import Any, Mapping, Protocol

from report_agent.connectors.base import QueryConnector, QueryPreview, SubmittedQuery
from report_agent.domain.validation import require_text

from .safety import UnsafeQueryError, validate_read_only_sql


class AuditSink(Protocol):
    def append_event(
        self, run_id: str, event_type: str, payload: Mapping[str, Any]
    ) -> int | None: ...


@dataclass(frozen=True)
class ExecutionBudget:
    max_rows: int
    max_timeout_seconds: int

    def __post_init__(self) -> None:
        if self.max_rows < 1 or self.max_timeout_seconds < 1:
            raise ValueError("execution budgets must be positive")


class ExecutionService:
    def __init__(
        self,
        connector: QueryConnector,
        allowed_sources: set[str],
        budget: ExecutionBudget,
        audit_sink: AuditSink | None = None,
        source_dialects: Mapping[str, str] | None = None,
    ):
        self.connector = connector
        self.allowed_sources = frozenset(allowed_sources)
        self.budget = budget
        self.audit_sink = audit_sink
        self.source_dialects = dict(source_dialects or {})

    def _validate(self, report_id: str, sql: str, source: str, timeout_seconds: int) -> None:
        require_text(report_id, "report_id")
        if source not in self.allowed_sources:
            raise UnsafeQueryError("unknown or unauthorized datasource")
        if timeout_seconds > self.budget.max_timeout_seconds or timeout_seconds < 1:
            raise UnsafeQueryError("timeout exceeds the configured budget")
        validate_read_only_sql(
            sql, self.budget.max_rows, self.source_dialects.get(source, "generic")
        )

    def submit(
        self,
        report_id: str,
        sql: str,
        source: str,
        timeout_seconds: int = 30,
        run_id: str | None = None,
        parameters: tuple[Any, ...] = (),
    ) -> SubmittedQuery:
        self._validate(report_id, sql, source, timeout_seconds)
        submitted = self.connector.submit(sql, source, timeout_seconds, parameters)
        if self.audit_sink is not None and run_id is not None:
            self.audit_sink.append_event(
                run_id,
                "query_submitted",
                {
                    "execution_id": submitted.execution_id,
                    "report_id": report_id,
                    "source": source,
                },
            )
        return submitted

    def preview(
        self,
        report_id: str,
        sql: str,
        source: str,
        preview_rows: int = 20,
        timeout_seconds: int = 30,
        run_id: str | None = None,
    ) -> QueryPreview:
        if preview_rows < 1 or preview_rows > self.budget.max_rows:
            raise UnsafeQueryError("preview size exceeds the configured row budget")
        submitted = self.submit(report_id, sql, source, timeout_seconds, run_id)
        status = self.connector.poll(submitted.execution_id)
        if status.status != "succeeded":
            raise RuntimeError(f"query did not succeed: {status.error_code or status.status}")
        return self.connector.fetch_preview(submitted.execution_id, preview_rows)
