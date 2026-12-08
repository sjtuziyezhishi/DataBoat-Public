"""Explicitly fake connector for tests and pre-company-data development."""

from copy import deepcopy
from typing import Any, Mapping

from .base import QueryPreview, QueryResultRef, QueryStatus, SubmittedQuery


class FakeQueryConnector:
    is_mock = True

    def __init__(
        self,
        schemas: Mapping[str, Mapping[str, list[str]]],
        canned_results: Mapping[str, list[dict[str, Any]]],
    ):
        if any(not source.startswith("mock-") for source in schemas):
            raise ValueError("fake datasource names must start with 'mock-'")
        self._schemas = deepcopy(dict(schemas))
        self._results = deepcopy(dict(canned_results))
        self._executions: dict[str, dict[str, Any]] = {}
        self._counter = 0

    def submit(
        self, sql: str, source: str, timeout_seconds: int,
        parameters: tuple[Any, ...] = (),
    ) -> SubmittedQuery:
        if source not in self._schemas:
            raise KeyError(source)
        self._counter += 1
        execution_id = f"mock-exec-{self._counter}"
        self._executions[execution_id] = {
            "status": "succeeded",
            "rows": deepcopy(self._results.get(sql, [])),
            "parameters": tuple(parameters),
        }
        return SubmittedQuery(execution_id)

    def poll(self, execution_id: str) -> QueryStatus:
        execution = self._executions[execution_id]
        return QueryStatus(execution_id, execution["status"])

    def fetch_preview(self, execution_id: str, limit: int) -> QueryPreview:
        rows = self._executions[execution_id]["rows"][:limit]
        return QueryPreview(execution_id, tuple(deepcopy(rows)))

    def fetch_result_ref(self, execution_id: str) -> QueryResultRef:
        if execution_id not in self._executions:
            raise KeyError(execution_id)
        return QueryResultRef(execution_id, f"protected://mock-results/{execution_id}")

    def cancel(self, execution_id: str) -> None:
        self._executions[execution_id]["status"] = "cancelled"

    def describe_schema(self, source: str) -> Mapping[str, list[str]]:
        return deepcopy(self._schemas[source])
