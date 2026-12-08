"""Provider-independent query APP boundary."""

from dataclasses import dataclass
from typing import Any, Mapping, Protocol


@dataclass(frozen=True)
class SubmittedQuery:
    execution_id: str


@dataclass(frozen=True)
class QueryStatus:
    execution_id: str
    status: str
    error_code: str = ""


@dataclass(frozen=True)
class QueryPreview:
    execution_id: str
    rows: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class QueryResultRef:
    execution_id: str
    result_ref: str


class QueryConnector(Protocol):
    is_mock: bool

    def submit(
        self, sql: str, source: str, timeout_seconds: int,
        parameters: tuple[Any, ...] = (),
    ) -> SubmittedQuery: ...
    def poll(self, execution_id: str) -> QueryStatus: ...
    def fetch_preview(self, execution_id: str, limit: int) -> QueryPreview: ...
    def fetch_result_ref(self, execution_id: str) -> QueryResultRef: ...
    def cancel(self, execution_id: str) -> None: ...
    def describe_schema(self, source: str) -> Mapping[str, list[str]]: ...
