"""Confirmed query contracts over the existing registered read-only gate.

This module has no credentials. The caller supplies a trusted registered fetcher;
the live factory uses the existing native ODBC transport, never FineReport.
"""
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import json

import sqlglot
from sqlglot import exp

from .namespaces import (
    RegisteredNamespaceCatalog, validate_registered_read_only_sql,
)
from report_agent.evaluation.result_equivalence import _cell


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _canonical(node):
    return node.sql(dialect='tsql', normalize=True, comments=False)


def validate_parameters(values, declarations):
    if not isinstance(values, dict) or set(values) != set(declarations):
        raise ValueError('Explicit complete parameter binding required')
    for key, value in values.items():
        kind = declarations[key]['type']
        if value is None and declarations[key].get('nullable') is True:
            continue
        if kind == 'text' and isinstance(value, str):
            continue
        if kind == 'integer' and type(value) is int:
            continue
        if kind == 'boolean' and type(value) is bool:
            continue
        if kind == 'decimal' and isinstance(value, str):
            if Decimal(value).is_finite():
                continue
        if kind == 'date' and isinstance(value, str):
            date.fromisoformat(value)
            continue
        raise ValueError('Parameter does not match declared type: ' + key)


def _bind(tree, parameters):
    used = set()

    def replace(node):
        if not isinstance(node, exp.Parameter):
            return node
        name = node.name
        if name not in parameters:
            raise ValueError('Unbound parameter')
        used.add(name)
        return exp.convert(parameters[name])

    bound = tree.transform(replace)
    if used != set(parameters):
        raise ValueError('Unused parameter')
    return bound


def prepare_query(sql, parameters, contract, *, max_rows=1000):
    from report_agent.execution.function_policy import validate_charindex_arity
    validate_charindex_arity(sql)
    if type(max_rows) is not int or not 1 <= max_rows <= 5000:
        raise ValueError('Finite result budget 1..5000 required')
    validate_parameters(parameters, contract['parameters'])
    catalog = RegisteredNamespaceCatalog(contract['resources'])
    trees = sqlglot.parse(sql, read='tsql')
    if len(trees) != 1 or not isinstance(trees[0], exp.Select):
        raise ValueError('Exactly one SELECT required')
    tree = trees[0]
    grouped=contract.get('aggregation_mode')=='grouped_v1'
    if any(isinstance(n, (exp.Subquery, exp.Window)) or (isinstance(n,exp.AggFunc) and not grouped) or
           (isinstance(n, exp.Select) and n is not tree) for n in tree.walk()):
        raise ValueError('Only flat detail queries are confirmed by this MVP')
    source = tree.args.get('from_')
    if not source or not isinstance(source.this, exp.Table) or not contract.get('source_expression'):
        raise ValueError('Explicit confirmed base source required')
    expected_source = sqlglot.parse_one('SELECT 1 FROM '+contract['source_expression'], read='tsql').args['from_'].this
    if _canonical(source.this) != _canonical(expected_source):
        raise ValueError('Confirmed base source changed')
    where = tree.args.get('where')
    terms = []

    def conjuncts(node):
        if isinstance(node, exp.Paren):
            return conjuncts(node.this)
        if isinstance(node, exp.And):
            return conjuncts(node.this) + conjuncts(node.expression)
        return [_canonical(node)]

    if where:
        terms = conjuncts(where.this)
    expected_terms = [_canonical(sqlglot.parse_one(p, read='tsql'))
                      for p in contract['required_predicates']]
    for required in expected_terms:
        if required not in terms:
            raise ValueError('Confirmed predicate absent from top-level conjunction')
    if sorted(terms) != sorted(expected_terms):
        raise ValueError('Unconfirmed predicate changes business scope')
    names = [node.alias_or_name for node in tree.expressions]
    if names != [column['name'] for column in contract['columns']]:
        raise ValueError('Confirmed output contract changed')
    expressions = contract.get('projection_expressions', {})
    if set(expressions) != set(names) or 'required_joins' not in contract:
        raise ValueError('Complete confirmed projections and JOIN contract required')
    for projection in tree.expressions:
        if projection.alias_or_name in expressions:
            actual = projection.this if isinstance(projection, exp.Alias) else projection
            expected = sqlglot.parse_one(expressions[projection.alias_or_name], read='tsql')
            if _canonical(actual) != _canonical(expected):
                raise ValueError('Confirmed projection changed')
    required_joins = contract.get('required_joins')
    if required_joins is not None:
        if [_canonical(j) for j in tree.args.get('joins', [])] != required_joins:
            raise ValueError('Confirmed JOIN contract changed')
    actual_groups=[_canonical(e) for e in tree.args['group'].expressions] if tree.args.get('group') else []
    if actual_groups!=[_canonical(sqlglot.parse_one(g,read='tsql')) for g in contract.get('group_by',[])]:raise ValueError('Confirmed grouping changed')
    if actual_groups and not grouped:raise ValueError('Grouping requires an aggregate contract')
    for key in ('having', 'qualify', 'offset', 'with_'):
        if tree.args.get(key):
            raise ValueError('MVP requires a flat confirmed detail query; grouping/CTE unsupported')
    if bool(tree.args.get('distinct')) != bool(contract.get('distinct', False)):
        raise ValueError('Confirmed DISTINCT changed')
    limit = tree.args.get('limit')
    actual_limit = int(limit.expression.this) if limit and isinstance(limit.expression, exp.Literal) and limit.expression.is_int else None
    if (limit and actual_limit is None) or actual_limit != contract.get('business_top'):
        raise ValueError('Confirmed business TOP changed')
    actual_order = [_canonical(e) for e in tree.args['order'].expressions] if tree.args.get('order') else []
    if actual_order != contract.get('order_by', []):
        raise ValueError('Confirmed ordering changed')
    bound = _bind(tree, parameters)
    bound_sql = bound.sql(dialect='tsql', comments=False)
    # Fetch one extra row so the transfer cap is never passed off as completeness.
    probe = bound.copy()
    probe.set('limit', exp.Limit(expression=exp.Literal.number(min(actual_limit or max_rows + 1, max_rows + 1))))
    probe_sql = probe.sql(dialect='tsql', comments=False)
    validate_registered_read_only_sql(probe_sql, max_rows + 1, catalog,
                                     default_database=contract['database'])
    return {'sql': sql, 'bound_sql': bound_sql, 'probe_sql': probe_sql,
            'columns': contract['columns'], 'parameters': parameters,
            'parameters_sha256': digest(parameters), 'query_sha256': digest(sql),
            'contract_sha256': digest(contract), 'source_id': contract['source_id'],
            'max_rows': max_rows}


def _value(value, kind):
    if isinstance(value, float):
        raise ValueError('Lossy float results are not accepted')
    if isinstance(value, (date, datetime)):
        value = value.isoformat()
    if isinstance(value, Decimal):
        value = str(value)
    if isinstance(value, bytes):
        value = value.hex().upper()
    if kind == 'boolean' and type(value) is int and value in (0, 1):
        value = bool(value)
    _cell(value, kind)
    return value


def execute_query(plan, fetch):
    """Fetcher must return native records and close its own transport on failure."""
    rows = fetch(plan['probe_sql'], plan['max_rows'] + 1)
    if not isinstance(rows, list) or len(rows) > plan['max_rows'] + 1:
        raise ValueError('Executor result budget or protocol invalid')
    columns = plan['columns']
    names = [c['name'] for c in columns]
    values = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != set(names):
            raise ValueError('Executor output columns changed')
        values.append([_value(row[c['name']], c['type']) for c in columns])
    truncated = len(values) > plan['max_rows']
    snapshot = {'columns': columns, 'rows': values[:plan['max_rows']],
                'complete': not truncated, 'truncated': truncated,
                'query_sha256': plan['query_sha256'],
                'parameters_sha256': plan['parameters_sha256'],
                'contract_sha256': plan['contract_sha256'], 'source_id': plan['source_id'],
                'executed_at': datetime.now(timezone.utc).isoformat(),
                'business_approved': False, 'database_modified': False}
    snapshot['sha256'] = digest(snapshot)
    return snapshot


def native_fetcher(runtime):
    """Admin-owned runtime config, excluded from all model payloads and HTML."""
    from report_agent.connectors.registered_native import RegisteredNativeReadonlyTransport
    catalog = RegisteredNamespaceCatalog(runtime['resources'])

    def fetch(sql, limit):
        cls=RegisteredNativeReadonlyTransport
        options={'remote_routes':runtime.get('remote_resource_routes',[])}
        if runtime.get('captured_linked_route'):
            from report_agent.connectors.captured_linked import CapturedLinkedReadonlyTransport
            cls=CapturedLinkedReadonlyTransport;options={'route':runtime['captured_linked_route']}
        transport = cls(
            {'profiles_file': runtime['profiles_file'], 'profile_id': runtime['profile_id'],
             'database': runtime['database']}, catalog=catalog,
            **options)
        try:
            transport.preflight()
            expected = runtime['expected_address']
            address = transport.fetch("SELECT TOP (1) CONVERT(nvarchar(128), "
                                      "CONNECTIONPROPERTY('local_net_address')) AS endpoint", 1)
            if address != [{'endpoint': expected}]:
                raise ValueError('Configured source endpoint changed')
            return transport.fetch(sql, limit)
        finally:
            transport.close()

    return fetch
