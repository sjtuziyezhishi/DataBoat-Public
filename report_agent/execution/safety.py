"""Conservative SQL read-only and budget checks."""

import re


class UnsafeQueryError(ValueError):
    pass


_FORBIDDEN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|MERGE|UPSERT|DROP|ALTER|CREATE|TRUNCATE|GRANT|REVOKE|CALL|EXEC(?:UTE)?)\b",
    re.IGNORECASE,
)
_LIMIT = re.compile(r"\bLIMIT\s+(\d+)(?:\s+OFFSET\s+\d+)?\s*;?\s*$", re.IGNORECASE)
_OUTER_TSQL_TOP = re.compile(
    r"^SELECT\s+(?:(?:ALL|DISTINCT)\s+)?TOP\s+(?:\(\s*(\d+)\s*\)|(\d+)\b)",
    re.IGNORECASE,
)
_UNSAFE_READ_SHAPES = re.compile(r"\b(INTO|UNION|EXCEPT|INTERSECT)\b", re.IGNORECASE)
_IDENTIFIER = r"(?:\[[^\]]+\]|[A-Za-z_][A-Za-z0-9_$#]*)"
_TABLE_SOURCE = re.compile(
    rf"\b(?:FROM|JOIN)\s+({_IDENTIFIER}(?:\s*\.\s*{_IDENTIFIER}){{0,2}})",
    re.IGNORECASE,
)
_TOKEN = re.compile(_IDENTIFIER)
_SQL_WORDS = {
    "select", "top", "all", "distinct", "from", "join", "left", "right",
    "inner", "outer", "full", "cross", "on", "where", "group", "by",
    "having", "order", "asc", "desc", "as", "and", "or", "not", "null",
    "is", "in", "exists", "like", "between", "case", "when", "then", "else", "end",
    "over", "partition", "rows", "range", "current", "row", "preceding",
    "following", "offset", "fetch", "next", "only", "with", "ties",
    "bit", "tinyint", "smallint", "int", "bigint", "decimal", "numeric",
    "money", "smallmoney", "float", "real", "date", "datetime",
    "datetime2", "smalldatetime", "time", "char", "varchar", "nchar",
    "nvarchar", "binary", "varbinary", "current_timestamp",
}
_SQL_FUNCTIONS = {
    "abs", "avg", "cast", "ceiling", "coalesce", "concat", "convert", "count",
    "dateadd", "datediff", "datepart", "day", "floor", "isnull", "len",
    "eomonth", "getdate", "lower", "ltrim", "max", "min", "month", "nullif",
    "round", "rtrim", "sum", "sysdatetime", "upper", "year",
}
_DATEPART = re.compile(
    r"\b(?:DATEADD|DATEDIFF|DATEPART)\s*\(\s*"
    r"(?:year|yy|yyyy|quarter|qq|q|month|mm|m|dayofyear|dy|y|day|dd|d|"
    r"week|wk|ww|weekday|dw|hour|hh|minute|mi|n|second|ss|s|millisecond|ms|"
    r"microsecond|mcs|nanosecond|ns)\s*,",
    re.IGNORECASE,
)


def _unquote(identifier: str) -> str:
    value = identifier.strip()
    return value[1:-1] if value.startswith("[") and value.endswith("]") else value


def _qualified_parts(value: str) -> tuple[str, ...]:
    return tuple(
        _unquote(item).casefold() for item in re.findall(_IDENTIFIER, value)
    )


def validate_sql_identifiers(
    sql: str, schema_refs, *, identifier_hypotheses=(), physical_required: bool = False
) -> None:
    """Fail closed when frozen U9 physical evidence is available."""
    table_prefix = "schema:u9:table:"
    column_prefix = "schema:u9:column:"
    allowed_tables = {
        _qualified_parts(ref.removeprefix(table_prefix))
        for ref in schema_refs if ref.startswith(table_prefix)
    }
    allowed_columns = {}
    for ref in schema_refs:
        if not ref.startswith(column_prefix):
            continue
        table_name, column_name = ref.removeprefix(column_prefix).rsplit(".", 1)
        allowed_columns.setdefault(_qualified_parts(table_name), set()).add(
            _unquote(column_name).casefold()
        )
    for hypothesis in identifier_hypotheses:
        target = _qualified_parts(hypothesis.physical_identifier)
        if hypothesis.identifier_kind == "table":
            allowed_tables.add(target)
        elif hypothesis.identifier_kind == "column":
            allowed_columns.setdefault(target[:-1], set()).add(target[-1])
    if not allowed_tables:
        if physical_required:
            raise UnsafeQueryError("SQL requires an allowed physical table reference")
        return
    scrubbed = re.sub(r"N?'(?:''|[^'])*'", "''", sql)
    aliases = {}
    spans = []
    sources = list(_TABLE_SOURCE.finditer(scrubbed))
    if not sources:
        raise UnsafeQueryError("SQL must reference an allowed physical table")
    for match in sources:
        table = _qualified_parts(match.group(1))
        if table not in allowed_tables:
            raise UnsafeQueryError(
                "SQL table is not authorized by physical evidence: "
                + ".".join(table)
            )
        aliases[table[-1]] = table
        end = match.end()
        alias_match = re.match(
            r"\s+(?:AS\s+)?(" + _IDENTIFIER + r")", scrubbed[end:], re.IGNORECASE
        )
        if alias_match:
            alias = _unquote(alias_match.group(1)).casefold()
            if alias not in _SQL_WORDS:
                aliases[alias] = table
                end += alias_match.end()
        spans.append((match.start(), end))
    chars = list(scrubbed)
    for start, end in spans:
        chars[start:end] = " " * (end - start)
    remainder = "".join(chars)
    output_aliases = {
        _unquote(match.group(1)).casefold()
        for match in re.finditer(
            r"\bAS\s+(" + _IDENTIFIER + r")", remainder, re.IGNORECASE
        )
    }
    projection = re.search(
        r"^\s*SELECT\s+(?:(?:ALL|DISTINCT)\s+)?TOP\s+"
        r"(?:\(\s*\d+\s*\)|\d+)\s+(.*?)\bFROM\b",
        scrubbed,
        re.IGNORECASE | re.DOTALL,
    )
    if projection:
        for segment in projection.group(1).split(","):
            match = re.search(r"\s+(" + _IDENTIFIER + r")\s*$", segment)
            if match and segment[:match.start()].strip():
                output_aliases.add(_unquote(match.group(1)).casefold())
    remainder = re.sub(
        r"\bAS\s+" + _IDENTIFIER, " ", remainder, flags=re.IGNORECASE
    )
    remainder = re.sub(r"@[A-Za-z_][A-Za-z0-9_]*", " ", remainder)
    remainder = _DATEPART.sub("DATEDIFF(", remainder)
    qualified_spans = []
    for match in re.finditer(
        rf"({_IDENTIFIER})\s*\.\s*({_IDENTIFIER})", remainder
    ):
        qualifier = _unquote(match.group(1)).casefold()
        column = _unquote(match.group(2)).casefold()
        table = aliases.get(qualifier)
        if table is None or column not in allowed_columns.get(table, set()):
            raise UnsafeQueryError(
                "SQL identifiers lack physical column evidence: "
                + f"{qualifier}.{column}"
            )
        qualified_spans.append(match.span())
    chars = list(remainder)
    for start, end in qualified_spans:
        chars[start:end] = " " * (end - start)
    remainder = "".join(chars)
    unknown = set()
    for match in _TOKEN.finditer(remainder):
        token = _unquote(match.group()).casefold()
        tail = remainder[match.end():].lstrip()
        if (
            token in _SQL_WORDS or token in aliases or token in output_aliases
            or (tail.startswith("(") and token in _SQL_FUNCTIONS)
        ):
            continue
        owners = [
            table for table in set(aliases.values())
            if token in allowed_columns.get(table, set())
        ]
        if len(owners) != 1:
            unknown.add(_unquote(match.group()))
    if unknown:
        raise UnsafeQueryError(
            "SQL identifiers lack physical column evidence: "
            + ", ".join(sorted(unknown))
        )


def validate_substantive_report_sql(sql: str) -> None:
    """Reject bounded SQL shapes that intentionally avoid producing a report."""
    scrubbed = re.sub(r"N?'(?:''|[^'])*'", "''", sql.strip())
    if re.search(
        r"\bWHERE\s+\(*\s*(?:0\s*\)*\s*=\s*\(*\s*1|1\s*\)*\s*=\s*\(*\s*0)\s*\)*",
        scrubbed,
        re.IGNORECASE,
    ):
        raise UnsafeQueryError("report SQL must not force an empty result")
    if re.match(r'^\s*WITH\b', scrubbed, re.IGNORECASE):
        import sqlglot
        from sqlglot import exp
        parsed_outer = sqlglot.parse_one(sql, read='tsql')
        if not isinstance(parsed_outer, exp.Select):
            raise UnsafeQueryError('report must be a SELECT')
        parsed_outer.set('with_', None)
        parsed_outer.set('with', None)
        scrubbed = re.sub(r"N?'(?:''|[^'])*'", "''", parsed_outer.sql(dialect='tsql'))
    projection = re.search(
        r"^\s*SELECT\s+(?:(?:ALL|DISTINCT)\s+)?TOP\s+"
        r"(?:\(\s*\d+\s*\)|\d+)\s+(.*?)\bFROM\b",
        scrubbed,
        re.IGNORECASE | re.DOTALL,
    )
    if projection is None:
        raise UnsafeQueryError("report SQL must expose a bounded projection")
    expressions = [item.strip() for item in projection.group(1).split(",")]
    wildcard = re.compile(rf"^(?:{_IDENTIFIER}\s*\.\s*)?\*$", re.IGNORECASE)
    if expressions and all(wildcard.match(item) for item in expressions):
        raise UnsafeQueryError("report SQL must project explicit business fields")
    constant = re.compile(
        rf"^(?:[-+]?\d+(?:\.\d+)?|NULL|'')"
        rf"(?:\s+(?:AS\s+)?{_IDENTIFIER})?$",
        re.IGNORECASE,
    )
    if expressions and all(constant.match(item) for item in expressions):
        raise UnsafeQueryError("report SQL must not use a constant-only projection")


def validate_read_only_preamble(sql: str, *, allow_set_operations: bool = False) -> str:
    normalized = sql.strip()
    if not normalized or not re.match(r"^(SELECT|WITH)\b", normalized, re.IGNORECASE):
        raise UnsafeQueryError("only SELECT or WITH queries are allowed")
    if _FORBIDDEN.search(normalized):
        raise UnsafeQueryError("mutating or administrative SQL is forbidden")
    if "--" in normalized or "/*" in normalized or "*/" in normalized:
        raise UnsafeQueryError("SQL comments require an AST safety validator")
    # Set operations require scope-aware AST validation of every branch and a
    # global outer bound. The legacy regex-only gate remains conservative.
    unsafe_shapes = re.compile(r"\bINTO\b", re.IGNORECASE) if allow_set_operations else _UNSAFE_READ_SHAPES
    if unsafe_shapes.search(normalized):
        raise UnsafeQueryError("SELECT INTO and set operations are forbidden")
    if ";" in normalized.rstrip(";"):
        raise UnsafeQueryError("stacked statements are forbidden")
    return normalized


def validate_read_only_sql(sql: str, max_rows: int, dialect: str = "generic") -> None:
    normalized = validate_read_only_preamble(sql)
    is_tsql = dialect.lower() in {"tsql", "sqlserver"}
    if is_tsql and normalized.upper().startswith("WITH"):
        raise UnsafeQueryError("T-SQL CTE queries require an AST safety validator")
    match = _OUTER_TSQL_TOP.match(normalized) if is_tsql else _LIMIT.search(normalized)
    if match is None:
        limiter = "outer SELECT TOP" if is_tsql else "LIMIT"
        raise UnsafeQueryError(f"an explicit {limiter} is required")
    if is_tsql:
        suffix = normalized[match.end():].lstrip().upper()
        if suffix.startswith("PERCENT") or re.search(r"\bWITH\s+TIES\b", normalized, re.IGNORECASE):
            raise UnsafeQueryError("TOP PERCENT and WITH TIES are forbidden")
    row_limit = int(match.group(1) or match.group(2)) if is_tsql else int(match.group(1))
    if row_limit > max_rows:
        raise UnsafeQueryError("query row limit exceeds the configured row budget")
