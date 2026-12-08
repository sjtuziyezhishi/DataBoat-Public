"""Bounded exact execution for frozen *synthetic* SQLite experiment sources.

SQLite is opened read-only and supplies native integer/text/datetime cells only.
An isolated DuckDB 1.4.2 in-memory database evaluates the registered SELECT;
no SQLite expression evaluation, external access, extensions, or credentials.
This is a measured experiment subset, not a SQL Server compatibility engine:
flat SELECTs, at most one JOIN, integer/DECIMAL arithmetic and exact aggregates.
Division, AVG, floating types and scientific literals are rejected even inside
a final DECIMAL cast. CAST targets must be explicit DECIMAL(p,s); character
lengths, default decimal scales and fractional-to-integer casts differ across
dialects and are unverified here. DECIMAL width/scale and overflow follow DuckDB.

See https://duckdb.org/docs/1.4/sql/data_types/numeric and
https://duckdb.org/docs/1.4/operations_manual/securing_duckdb/overview .
DuckDB settings are defense in depth; this is not an arbitrary-SQL sandbox.
"""
from contextlib import closing
from copy import deepcopy
from datetime import datetime
import hashlib
from pathlib import Path
import re
import sqlite3

import sqlglot
from sqlglot import exp

from core.execution import digest
from core.execution.namespaces import RegisteredNamespaceCatalog, validate_registered_read_only_sql


_ORIGIN = 'SYSTEM_TEST_SYNTHETIC'
_DUCKDB_VERSION = '1.4.2'
_MAX_SOURCE_ROWS = 1000
_MAX_SOURCE_BYTES = 16 * 1024 * 1024
_SOURCE_TYPES = {'text': 'VARCHAR', 'integer': 'BIGINT', 'datetime': 'TIMESTAMP'}
_EXACT_FUNCTIONS = frozenset('ABS CAST TRY_CAST COALESCE CONCAT COUNT LOWER LTRIM RTRIM TRIM '
                            'MAX MIN NULLIF REPLACE SUM UPPER LENGTH SUBSTRING LEFT RIGHT '
                            'YEAR MONTH DAY'.split())
_STRUCTURAL_FUNCTIONS = (exp.And, exp.Or, exp.Case, exp.If)


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', value):
        raise ValueError('Synthetic fixture identifier required')
    return value


def _metadata(case_or_tables):
    if not isinstance(case_or_tables, dict):
        raise ValueError('Explicit synthetic source metadata required')
    if 'sqlite_data' in case_or_tables:
        if case_or_tables.get('synthetic') is not True or case_or_tables.get('origin') != _ORIGIN:
            raise ValueError('Explicit synthetic case required')
        data = case_or_tables['sqlite_data']
    else:
        data = case_or_tables
    if not isinstance(data, dict) or data.get('origin') != _ORIGIN:
        raise ValueError('Explicit synthetic source origin required')
    tables = data.get('tables')
    if not isinstance(tables, list) or not 1 <= len(tables) <= 20:
        raise ValueError('Synthetic table budget 1..20 required')
    result = []
    for table in tables:
        name = _identifier(table['name'])
        columns = table['columns']
        if not isinstance(columns, list) or not 1 <= len(columns) <= 100:
            raise ValueError('Synthetic column budget 1..100 required')
        checked = []
        for column in columns:
            cname = _identifier(column['name'])
            if column['type'] not in _SOURCE_TYPES:
                raise ValueError('Unsupported synthetic source type')
            checked.append(dict(name=cname, type=column['type']))
        if len({c['name'].casefold() for c in checked}) != len(checked):
            raise ValueError('Unique synthetic columns required')
        result.append(dict(name=name, columns=checked))
    if len({t['name'].casefold() for t in result}) != len(result):
        raise ValueError('Unique synthetic tables required')
    # Deliberately discard rows, evaluator material and all generation inputs.
    return result


def _fingerprint(path):
    if not path.is_file():
        raise FileNotFoundError(path)
    if path.stat().st_size > _MAX_SOURCE_BYTES:
        raise ValueError('Synthetic source byte budget exceeded')
    if any(Path(str(path) + suffix).exists() for suffix in ('-wal', '-shm', '-journal')):
        raise ValueError('Frozen synthetic source must have no journal sidecars')
    sha = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            sha.update(chunk)
    return sha.hexdigest()


def _read_source(path, tables):
    result = []
    remaining = _MAX_SOURCE_ROWS
    # immutable avoids SQLite creating a WAL shared-memory sidecar. The source
    # is separately fingerprint-bound and must not be concurrently modified.
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as source:
        source.execute('PRAGMA query_only=ON')
        source.execute('PRAGMA trusted_schema=OFF')
        objects = source.execute('SELECT type, name, sql FROM sqlite_master').fetchall()
        if (len(objects) != len(tables) or
                any(kind != 'table' or not sql or not re.match(r'CREATE\s+TABLE\s', sql, re.I)
                    for kind, name, sql in objects) or
                {name for kind, name, sql in objects} != {t['name'] for t in tables}):
            raise ValueError('Source schema must contain only declared ordinary tables')
        for table in tables:
            name = table['name']
            columns = table['columns']
            actual = source.execute('PRAGMA table_xinfo("' + name + '")').fetchall()
            if ([(r[1], r[2].casefold()) for r in actual] !=
                    [(c['name'], c['type']) for c in columns] or any(r[6] != 0 for r in actual)):
                raise ValueError('Source table schema differs from synthetic metadata')
            projection = ', '.join('"' + c['name'] + '"' for c in columns)
            rows = source.execute('SELECT ' + projection + ' FROM "' + name + '" LIMIT ?',
                                  (remaining + 1,)).fetchall()
            if len(rows) > remaining:
                raise ValueError('Synthetic source row budget exceeds 1000')
            remaining -= len(rows)
            native = []
            for row in rows:
                values = []
                for value, column in zip(row, columns):
                    kind = column['type']
                    if value is not None:
                        if kind == 'integer' and type(value) is not int:
                            raise ValueError('Exact integer source type required; float forbidden')
                        if kind in ('text', 'datetime') and type(value) is not str:
                            raise ValueError('Exact text/datetime source type required')
                        if kind == 'datetime':
                            if re.search(r'\.\d{7,}', value):
                                raise ValueError('Datetime source precision beyond microseconds unsupported')
                            value = datetime.fromisoformat(value)
                            if value.tzinfo is not None:
                                raise ValueError('Timezone-bearing synthetic datetime unsupported')
                    values.append(value)
                native.append(tuple(values))
            result.append((table, native))
    return result


def _validated_tree(sql, limit, catalog):
    if type(limit) is not int or not 1 <= limit <= 5001:
        raise ValueError('Finite fetch limit budget 1..5001 required')
    if not isinstance(sql, str) or len(sql) > 32768:
        raise ValueError('Synthetic SQL input budget exceeded')
    validate_registered_read_only_sql(sql, limit, catalog, default_database='synthetic')
    tree = sqlglot.parse_one(sql, read='tsql')
    nodes = list(tree.walk())
    if len(nodes) > 2000 or len(tree.args.get('joins', [])) > 1:
        raise ValueError('Exact synthetic SELECT/JOIN budget exceeded')
    if any(isinstance(n, (exp.Subquery, exp.Window, exp.CTE)) or
           (isinstance(n, exp.Select) and n is not tree) for n in nodes):
        raise ValueError('Only flat exact synthetic SELECTs are supported')
    if any(isinstance(n, (exp.Div, exp.IntDiv, exp.Pow, exp.Avg)) for n in nodes):
        raise ValueError('Approximate arithmetic/division is outside the exact subset')
    for node in nodes:
        if isinstance(node, exp.DataType):
            params = node.expressions
            if (node.this != exp.DataType.Type.DECIMAL or len(params) != 2 or
                    any(not isinstance(p.this, exp.Literal) or not p.this.is_int for p in params)):
                raise ValueError('Only explicit DECIMAL(p,s) casts are supported by the exact subset')
            precision, scale = (int(p.this.this) for p in params)
            if not 1 <= precision <= 38 or not 0 <= scale <= precision:
                raise ValueError('DECIMAL precision/scale outside supported exact bounds')
        if isinstance(node, exp.Literal) and not node.is_string:
            number = node.this
            if ('e' in number.casefold() or not re.fullmatch(r'\d+(?:\.\d*)?', number)
                    or len(number.replace('.', '')) > 38):
                # DuckDB may bind oversized numeric literals as DOUBLE. A
                # surrounding text/DECIMAL cast must not hide that rounding.
                raise ValueError('Numeric literal outside supported exact precision')
        if isinstance(node, exp.Func) and type(node) not in _STRUCTURAL_FUNCTIONS:
            name = node.name.upper() if isinstance(node, exp.Anonymous) else node.sql_name().upper()
            if name not in _EXACT_FUNCTIONS:
                raise ValueError('Function not supported by exact synthetic executor: ' + name)
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            raise ValueError('Only ordinary synthetic tables are supported')
        table.set('catalog', None)
        table.set('db', None)
    return tree


def make_exact_fixture_fetcher(database_path, case_or_tables):
    """Return fetch(sql, limit), using only a frozen synthetic source.

    Accept a case marked synthetic=True with SYSTEM_TEST_SYNTHETIC origin, or
    its sqlite_data envelope with the same origin. Only names and declared
    types are retained; rows are always read from the existing SQLite file.
    The caller must still use prepare_query/execute_query for contract checking.
    """
    tables = _metadata(case_or_tables)
    path = Path(database_path).resolve()
    expected = _fingerprint(path)
    resources = [dict(database='synthetic', schema='dbo', table=t['name'],
                      columns=deepcopy(t['columns']), source_sha256=digest(t), provenance=_ORIGIN)
                 for t in tables]
    catalog = RegisteredNamespaceCatalog(resources)

    def fetch(sql, limit):
        tree = _validated_tree(sql, limit, catalog)
        if _fingerprint(path) != expected:
            raise ValueError('Frozen synthetic source fingerprint changed')
        source = _read_source(path, tables)
        if _fingerprint(path) != expected:
            raise ValueError('Frozen synthetic source fingerprint changed during read')
        try:
            import duckdb
        except ImportError as error:
            raise RuntimeError('Exact fixtures require the experiments extra (duckdb==1.4.2)') from error
        if duckdb.__version__ != _DUCKDB_VERSION:
            raise RuntimeError('Exact synthetic executor requires duckdb==' + _DUCKDB_VERSION)
        config = dict(enable_external_access='false', autoload_known_extensions='false',
                      autoinstall_known_extensions='false', allow_community_extensions='false',
                      allow_unsigned_extensions='false', allow_persistent_secrets='false',
                      threads='1', memory_limit='128MB', temp_directory='')
        with closing(duckdb.connect(':memory:', config=config)) as target:
            target.execute('SET lock_configuration = true')
            for table, rows in source:
                definition = ', '.join('"' + c['name'] + '" ' + _SOURCE_TYPES[c['type']]
                                       for c in table['columns'])
                target.execute('CREATE TABLE "' + table['name'] + '" (' + definition + ')')
                if rows:
                    target.executemany('INSERT INTO "' + table['name'] + '" VALUES (' +
                                       ', '.join('?' for c in table['columns']) + ')', rows)
            cursor = target.execute(tree.sql(dialect='duckdb', unsupported_level=sqlglot.ErrorLevel.RAISE))
            names = [c[0] for c in cursor.description]
            if len(set(names)) != len(names):
                raise ValueError('Unique exact synthetic output columns required')
            rows = cursor.fetchmany(limit)
            if any(isinstance(value, float) for row in rows for value in row):
                raise ValueError('Lossy float result outside exact synthetic subset')
            return [dict(zip(names, row)) for row in rows]

    return fetch
