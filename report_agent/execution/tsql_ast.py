"""Scope-aware T-SQL validation and physical-column lineage reporting."""

from __future__ import annotations

from dataclasses import dataclass, asdict
import multiprocessing
import re
import math
import json
import tempfile
from pathlib import Path

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope

from report_agent.execution.safety import UnsafeQueryError
from report_agent.execution.table_sources import normalize_builtin_table_sources
from report_agent.execution.recursive_cte import normalize_tsql_recursive_ctes
from report_agent.domain.artifacts import IdentifierHypothesis


@dataclass(frozen=True)
class LineageLeaf:
    table: str
    column: str
    evidence_ref: str


@dataclass(frozen=True)
class LineageReport:
    statement_type: str
    outer_row_limit: int
    physical_tables: tuple[str, ...]
    physical_leaves: tuple[LineageLeaf, ...]
    derived_outputs: tuple[str, ...]


def _identifier_parts(value: str) -> tuple[str, ...]:
    return tuple(
        item[1:-1].casefold() if item.startswith("[") else item.casefold()
        for item in re.findall(r"(?:\[[^\]]+\]|[^\W\d][\w$#]*)", value)
    )


def _catalog_component(value: str) -> str:
    # Evidence references hold literal physical names, not SQL expressions.
    # Tokenizing them as ASCII SQL silently loses Chinese/punctuated columns.
    if not value or '\x00' in value:
        raise UnsafeQueryError('empty or invalid physical catalog identifier')
    return (value[1:-1].replace(']]',']') if value.startswith('[') and value.endswith(']') else value).casefold()


def _authorized_schema(schema_refs, identifier_hypotheses):
    tables: dict[str, str] = {}
    columns: dict[str, dict[str, str]] = {}
    evidence: dict[tuple[str, str], str] = {}
    for ref in schema_refs:
        if ref.startswith("schema:u9:table:"):
            raw=ref.removeprefix("schema:u9:table:")
            tables[_catalog_component(raw.rsplit('.',1)[-1])] = ref
        elif ref.startswith("schema:u9:column:"):
            raw = ref.removeprefix("schema:u9:column:")
            table_raw, column_raw = raw.rsplit(".", 1)
            table = _catalog_component(table_raw.rsplit('.',1)[-1])
            column = _catalog_component(column_raw)
            tables.setdefault(table, f"schema:u9:table:{table_raw}")
            columns.setdefault(table, {})[column] = "UNKNOWN"
            evidence[(table, column)] = ref
    for item in identifier_hypotheses:
        parts = _identifier_parts(item.physical_identifier)
        if item.identifier_kind == "table" and parts:
            tables.setdefault(parts[-1], item.evidence_refs[0])
        elif item.identifier_kind == "column" and len(parts) >= 2:
            table, column = parts[-2:]
            tables.setdefault(table, item.evidence_refs[0])
            columns.setdefault(table, {})[column] = "UNKNOWN"
            evidence[(table, column)] = item.evidence_refs[0]
    schema = {table: columns.get(table, {}) for table in tables}
    return schema, tables, evidence


def _outer_limit(statement: exp.Select, max_rows: int) -> int:
    limit = statement.args.get("limit")
    expression = None if limit is None else limit.args.get("expression")
    if (not isinstance(expression, exp.Literal) or not expression.is_int
            or limit.args.get('limit_options')):
        raise UnsafeQueryError("an explicit outer SELECT TOP is required")
    value = int(expression.this)
    if value < 1 or value > max_rows:
        raise UnsafeQueryError("query row limit exceeds the configured row budget")
    return value


def _unsafe_projection_star(statement: exp.Select) -> bool:
    cte_names = {cte.alias_or_name.casefold() for cte in statement.find_all(exp.CTE)}
    for star in statement.find_all(exp.Star):
        if isinstance(star.parent, exp.Count):
            continue
        owner = star.find_ancestor(exp.Select)
        from_clause = None if owner is None else owner.args.get("from_")
        source = None if from_clause is None else from_clause.this
        closed_source = isinstance(source, (exp.Values, exp.Subquery)) or (
            isinstance(source, exp.Table) and source.name.casefold() in cte_names
        )
        if not closed_source or owner.args.get("joins"):
            return True
    return False


def validate_tsql_ast(
    sql: str,
    schema_refs,
    *,
    identifier_hypotheses=(),
    max_rows: int = 1000,
) -> LineageReport:
    """Validate one bounded SELECT and trace every column to an authorized leaf."""
    try:
        statements = sqlglot.parse(sql, read="tsql")
    except ParseError as exc:
        raise UnsafeQueryError(f"invalid T-SQL: {exc}") from exc
    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        raise UnsafeQueryError("exactly one SELECT statement is required")
    statement = normalize_tsql_recursive_ctes(statements[0])
    row_limit = _outer_limit(statement, max_rows)
    if _unsafe_projection_star(statement):
        raise UnsafeQueryError("SELECT star is not allowed")
    statement = normalize_builtin_table_sources(statement)

    schema, allowed_tables, evidence = _authorized_schema(
        schema_refs, identifier_hypotheses
    )
    if not schema:
        raise UnsafeQueryError("SQL requires authorized physical schema evidence")
    cte_names = {cte.alias_or_name.casefold() for cte in statement.find_all(exp.CTE)}
    referenced_tables = {
        table_expr.name.casefold() for table_expr in statement.find_all(exp.Table)
    } - cte_names
    unauthorized_tables = sorted(referenced_tables - set(allowed_tables))
    if unauthorized_tables:
        raise UnsafeQueryError(
            "SQL table is not authorized by physical evidence: "
            + ", ".join(unauthorized_tables)
        )
    missing_column_evidence = sorted(
        table for table in referenced_tables if not schema.get(table)
    )
    if missing_column_evidence:
        raise UnsafeQueryError(
            "SQL tables lack physical column evidence: "
            + ", ".join(missing_column_evidence)
        )
    qualification_schema = {
        table: column_map for table, column_map in schema.items() if column_map
    }
    try:
        qualified = qualify(
            statement,
            dialect="tsql",
            schema=qualification_schema,
            validate_qualify_columns=True,
            quote_identifiers=False,
        )
    except (SqlglotError, ValueError) as exc:
        raise UnsafeQueryError(
            f"SQL identifiers lack physical column evidence: {exc}"
        ) from exc

    physical_tables = set()
    leaves: dict[tuple[str, str], LineageLeaf] = {}
    derived_outputs = set()
    for table_expr in qualified.find_all(exp.Table):
        table = table_expr.name.casefold()
        if table in cte_names:
            continue
        if table not in allowed_tables:
            raise UnsafeQueryError(
                f"SQL table is not authorized by physical evidence: {table}"
            )
        physical_tables.add(table)
    for scope in traverse_scope(qualified):
        for column_expr in scope.columns:
            qualifier = column_expr.table.casefold()
            column = column_expr.name.casefold()
            source = scope.sources.get(qualifier)
            if isinstance(source, exp.Table):
                table = source.name.casefold()
                ref = evidence.get((table, column))
                if ref is None:
                    raise UnsafeQueryError(
                        "SQL identifiers lack physical column evidence: "
                        f"{table}.{column}"
                    )
                leaves[(table, column)] = LineageLeaf(table, column, ref)
            else:
                derived_outputs.add(f"{qualifier}.{column}")
    return LineageReport(
        "select",
        row_limit,
        tuple(sorted(physical_tables)),
        tuple(leaves[key] for key in sorted(leaves)),
        tuple(sorted(derived_outputs)),
    )


def _validation_worker(result_path, request_path):
    try:
        request_file = Path(request_path)
        if request_file.stat().st_size > 64*1024*1024:
            raise ValueError('Lineage validation input exceeds byte budget')
        request = json.loads(request_file.read_text(encoding='utf8'))
        packet = {'status': 'ok', 'value': asdict(validate_tsql_ast(
            request['sql'],
            tuple(request['schema_refs']),
            identifier_hypotheses=tuple(IdentifierHypothesis(**item)
                                       for item in request['identifier_hypotheses']),
            max_rows=request['max_rows'],
        ))}
    except Exception as exc:  # child boundary returns only a public diagnostic
        packet = {'status': 'error', 'value': str(exc)[:8000]}
    path = Path(result_path)
    with path.open('x', encoding='utf8') as stream:
        json.dump(packet, stream, ensure_ascii=True)
    # Parent reads only after normal child exit AND this completed marker. A
    # killed writer's partial file is never interpreted as a validation result.
    path.with_suffix('.done').write_bytes(b'1')


def validate_tsql_ast_with_timeout(
    sql: str,
    schema_refs,
    *,
    identifier_hypotheses=(),
    max_rows: int = 1000,
    timeout_seconds: float = 5,
) -> LineageReport:
    """Run AST/lineage analysis in a disposable worker with a child deadline."""
    if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds) or timeout_seconds <= 0):
        raise ValueError("timeout_seconds must be positive")
    context = multiprocessing.get_context("spawn")
    # Large schema lineage must not traverse a process Queue: its feeder can
    # prevent child exit, and Queue.get's timeout does not cover a partial frame.
    # Requests must also avoid spawn's bootstrap pipe: start() can otherwise
    # block writing a large request after an early child-import failure, before
    # join(timeout) begins. Only private spool paths cross that pipe.
    # The timeout bounds child analysis/publication, not parent filesystem IO.
    with tempfile.TemporaryDirectory(prefix='evoquery-lineage-') as directory:
        path = Path(directory)/'result.json'
        request_path = Path(directory)/'request.json'
        try:
            request = json.dumps({'sql': sql, 'schema_refs': list(schema_refs),
                'identifier_hypotheses': [asdict(item) for item in identifier_hypotheses],
                'max_rows': max_rows}, ensure_ascii=True, allow_nan=False)
        except (TypeError, ValueError) as error:
            raise UnsafeQueryError('Invalid lineage validation input') from error
        if len(request.encode('utf8')) > 64*1024*1024:
            raise UnsafeQueryError('Lineage validation input exceeds byte budget')
        request_path.write_text(request, encoding='utf8')
        process = context.Process(target=_validation_worker,
            args=(str(path), str(request_path)))
        started = False
        try:
            process.start(); started = True
            process.join(timeout_seconds)
            if process.is_alive():
                raise UnsafeQueryError("T-SQL lineage validation timed out")
            if process.exitcode != 0 or not path.is_file() or not path.with_suffix('.done').is_file():
                raise UnsafeQueryError("T-SQL lineage validator exited without a result")
            if path.with_suffix('.done').read_bytes() != b'1' or path.stat().st_size > 64*1024*1024:
                raise UnsafeQueryError('Invalid lineage validation result')
            try:
                packet = json.loads(path.read_text(encoding='utf8'))
                if packet['status'] == 'error':
                    raise UnsafeQueryError(packet['value'])
                if packet['status'] != 'ok': raise ValueError('Invalid result status')
                value = packet['value']
                return LineageReport(value['statement_type'], value['outer_row_limit'],
                    tuple(value['physical_tables']),
                    tuple(LineageLeaf(**leaf) for leaf in value['physical_leaves']),
                    tuple(value['derived_outputs']))
            except (KeyError, TypeError, json.JSONDecodeError) as error:
                raise UnsafeQueryError('Invalid lineage validation result') from error
        finally:
            if started:
                if process.is_alive(): process.terminate()
                process.join()
                process.close()
