"""Read-only SQL Server configuration and safe named-parameter binding."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Mapping
import uuid

from report_agent.connectors.base import (
    QueryPreview,
    QueryResultRef,
    QueryStatus,
    SubmittedQuery,
)
from report_agent.execution.safety import validate_read_only_sql


@dataclass(frozen=True)
class SQLServerReadonlyConfig:
    host: str
    database: str
    user: str
    password: str = field(repr=False)
    driver: str = "ODBC Driver 18 for SQL Server"
    identity_mode: str = "strict_reader"
    trust_server_certificate: bool = False

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "SQLServerReadonlyConfig":
        names = (
            "U9_REVIEW_HOST", "U9_REVIEW_DATABASE", "U9_REVIEW_USER",
            "U9_REVIEW_PASSWORD",
        )
        missing = [name for name in names if not env.get(name, "").strip()]
        if missing:
            raise ValueError("missing review configuration: " + ", ".join(missing))
        values = [env[name].strip() for name in names]
        driver = env.get("U9_REVIEW_DRIVER", "ODBC Driver 18 for SQL Server").strip()
        if any(";" in value for value in (*values, driver)):
            raise ValueError("review configuration values must not contain semicolons")
        mode=env.get("U9_REVIEW_IDENTITY_MODE","strict_reader")
        from report_agent.connectors.identity_policy import validate_identity_mode
        validate_identity_mode(mode)
        trust=env.get("U9_REVIEW_TRUST_SERVER_CERTIFICATE","false").casefold()
        if trust not in {'true','false','1','0'}:raise ValueError("invalid certificate trust option")
        return cls(*values, driver, identity_mode=mode,trust_server_certificate=trust in {'true','1'})

    def connection_string(self) -> str:
        return ";".join((
            f"DRIVER={{{self.driver}}}",
            f"SERVER={self.host}",
            f"DATABASE={self.database}",
            f"UID={self.user}",
            f"PWD={self.password}",
            "Encrypt=yes",
            "TrustServerCertificate="+("yes" if self.trust_server_certificate else "no"),
            "ApplicationIntent=ReadOnly",
        ))


_PARAMETER = re.compile(r"@[A-Za-z_][A-Za-z0-9_]*")


def bind_named_parameters(
    sql: str, parameters: Mapping[str, Any], *, reject_unused: bool = True
) -> tuple[str, tuple[Any, ...]]:
    """Convert T-SQL @names outside string literals into ODBC qmark bindings."""
    normalized = {str(key).casefold().lstrip("@"): value for key, value in parameters.items()}
    output = []
    values = []
    used = set()
    index = 0
    in_string = False
    while index < len(sql):
        char = sql[index]
        if char == "'":
            output.append(char)
            if in_string and index + 1 < len(sql) and sql[index + 1] == "'":
                output.append("'")
                index += 2
                continue
            in_string = not in_string
            index += 1
            continue
        if not in_string and char == "@":
            match = _PARAMETER.match(sql, index)
            if match:
                name = match.group()[1:].casefold()
                if name not in normalized:
                    raise ValueError(f"missing bound parameter: {name}")
                output.append("?")
                values.append(normalized[name])
                used.add(name)
                index = match.end()
                continue
        output.append(char)
        index += 1
    unused = sorted(set(normalized) - used)
    if reject_unused and unused:
        raise ValueError("unused bound parameters: " + ", ".join(unused))
    return "".join(output), tuple(values)


class SQLServerReadonlyConnector:
    """Synchronous bounded SELECT adapter; raw rows live only in process memory."""

    is_mock = False

    def __init__(self, config: SQLServerReadonlyConfig, *, connect=None, max_rows=1000, schema_refs=()):
        if max_rows < 1:
            raise ValueError("max_rows must be positive")
        if connect is None:
            try:
                import pyodbc
            except ImportError as exc:
                raise RuntimeError("pyodbc is required for live U9 review") from exc
            connect = pyodbc.connect
        self.config = config
        self._connect = connect
        self.max_rows = max_rows
        self.schema_refs = tuple(schema_refs)
        self._executions: dict[str, dict[str, Any]] = {}

    def submit(
        self,
        sql: str,
        source: str,
        timeout_seconds: int,
        parameters: tuple[Any, ...] = (),
    ) -> SubmittedQuery:
        if source != "u9-review":
            raise ValueError("SQL Server connector only accepts u9-review")
        validate_read_only_sql(sql, self.max_rows, "tsql")
        if self.config.identity_mode=="application_guard_only":
            from report_agent.execution.shared_validation import validate_evidenced_read_only_sql
            validate_evidenced_read_only_sql(sql,self.max_rows,"tsql",self.schema_refs)
        return self._execute(sql, parameters, timeout_seconds)

    def submit_named(self, sql, source, timeout_seconds, parameters):
        if source != "u9-review":
            raise ValueError("SQL Server connector only accepts u9-review")
        from report_agent.connectors.named_execution import prepare_named_readonly_execution
        command, values = prepare_named_readonly_execution(
            sql, parameters, self.schema_refs, self.max_rows)
        return self._execute(command, values, timeout_seconds)

    def _execute(self, sql, parameters, timeout_seconds):
        execution_id = f"u9-review-{uuid.uuid4().hex}"
        connection = None
        try:
            from report_agent.connectors.identity_policy import reject_admin_name,verify_reader_identity
            reject_admin_name(self.config.user,mode=self.config.identity_mode)
            connection = self._connect(
                self.config.connection_string(),
                autocommit=True,
                timeout=timeout_seconds,
                readonly=True,
            )
            connection.timeout=timeout_seconds
            cursor = connection.cursor()
            identity_flags=verify_reader_identity(cursor,mode=self.config.identity_mode)
            cursor.execute(sql, *parameters)
            rows = cursor.fetchmany(self.max_rows + 1)
            columns = tuple(item[0] for item in (cursor.description or ()))
            truncated = len(rows) > self.max_rows
            rows = rows[:self.max_rows]
            self._executions[execution_id] = {
                "status": "succeeded",
                "rows": tuple(dict(zip(columns, row)) for row in rows),
                "truncated": truncated,
                "error_code": "",
                "identity_mode":self.config.identity_mode,
                "identity_permission_flags":identity_flags,
                "database_readonly_enforced":False,
            }
        except Exception as exc:
            self._executions[execution_id] = {
                "status": "failed", "rows": (), "truncated": False,
                "error_code": type(exc).__name__,
            }
        finally:
            if connection is not None:
                connection.close()
        return SubmittedQuery(execution_id)

    def poll(self, execution_id: str) -> QueryStatus:
        value = self._executions[execution_id]
        return QueryStatus(execution_id, value["status"], value["error_code"])

    def fetch_preview(self, execution_id: str, limit: int) -> QueryPreview:
        value = self._executions[execution_id]
        return QueryPreview(execution_id, tuple(value["rows"][:limit]))

    def fetch_result_ref(self, execution_id: str) -> QueryResultRef:
        if execution_id not in self._executions:
            raise KeyError(execution_id)
        return QueryResultRef(execution_id, f"protected://u9-review/{execution_id}")

    def cancel(self, execution_id: str) -> None:
        if execution_id in self._executions:
            self._executions[execution_id]["status"] = "cancelled"

    def describe_schema(self, source: str):
        if source != "u9-review":
            raise KeyError(source)
        raise RuntimeError("live schema discovery is disabled; use the frozen dictionary")
