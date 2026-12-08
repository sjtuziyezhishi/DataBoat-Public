"""Compile flat, evidenced catalog aliases into administrator-pinned namespaces.

Business expressions and parameters remain model authored. Only physical table
identifiers are bound; the validation copy reuses the registered SELECT gate.
"""
import re

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from report_agent.execution.registered_namespaces import (
    RegisteredNamespaceCatalog, validate_registered_read_only_sql,
)


def validate_namespace_evidence(bindings, schema_refs):
    """Check alias/column closure before paying for model generation."""
    by_alias = _binding_aliases(bindings)
    if not isinstance(schema_refs, (list, tuple, set, frozenset)):
        raise ValueError('Explicit schema references required')
    visible = {}
    for ref in schema_refs:
        if not isinstance(ref, str):
            raise ValueError('Explicit schema references required')
        if ref.startswith('schema:u9:table:dbo.'):
            visible.setdefault(ref.removeprefix('schema:u9:table:dbo.').casefold(), set())
        elif ref.startswith('schema:u9:column:dbo.'):
            table, column = ref.removeprefix('schema:u9:column:dbo.').rsplit('.', 1)
            visible.setdefault(table.casefold(), set()).add(column.casefold())
        elif ref.startswith(('schema:u9:table:', 'schema:u9:column:')):
            raise ValueError('Namespace aliases require dbo evidence')
    for alias, columns in visible.items():
        if alias not in by_alias:
            raise ValueError('Physical namespace alias is not registered')
        actual = {c['name'].casefold() for c in by_alias[alias]['resource']['columns']}
        if columns != actual:
            raise ValueError('Complete binding columns must match visible evidence')


def _binding_aliases(bindings):
    if not isinstance(bindings, list):
        raise ValueError('Explicit physical namespace bindings required')
    by_alias = {}
    for row in bindings:
        if not isinstance(row, dict) or set(row) != {'alias', 'resource', 'server'}:
            raise ValueError('Invalid physical namespace binding')
        alias, server = row['alias'], row['server']
        if not isinstance(alias, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}', alias):
            raise ValueError('Simple catalog alias required')
        if server is not None and (not isinstance(server, str) or
                not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,127}', server)):
            raise ValueError('Invalid pinned server alias')
        if alias.casefold() in by_alias:
            raise ValueError('Duplicate catalog alias')
        RegisteredNamespaceCatalog([row['resource']])
        by_alias[alias.casefold()] = row
    return by_alias


def bind_physical_namespaces(sql, bindings, schema_refs, max_rows, *,
                             table_budget=20, max_schema_records=5000,
                             include_servers=True):
    from report_agent.execution.function_policy import validate_charindex_arity
    validate_charindex_arity(sql)
    if not isinstance(bindings, list):
        raise ValueError('Explicit physical namespace bindings required')
    if (type(include_servers) is not bool or
            type(table_budget) is not int or not 1 <= table_budget <= 20 or
            type(max_schema_records) is not int or not 1 <= max_schema_records <= 5000):
        raise ValueError('Invalid namespace evidence budget')
    by_alias = _binding_aliases(bindings)
    statements = [s for s in sqlglot.parse(sql, read='tsql') if s is not None]
    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        raise ValueError('One SELECT required for namespace binding')
    tree = statements[0]
    from report_agent.execution.sensitive_values import reject_sensitive_value_columns
    reject_sensitive_value_columns(tree)
    available = {}
    for ref in schema_refs:
        if ref.startswith('schema:u9:column:dbo.'):
            table, column = ref.removeprefix('schema:u9:column:dbo.').rsplit('.', 1)
            available.setdefault(table.casefold(), set()).add(column.casefold())
    used = {}
    for scope in traverse_scope(tree):
        for source in scope.sources.values():
            if not isinstance(source, exp.Table) or not isinstance(source.this, exp.Identifier):
                continue
            if source.catalog or source.db and source.db.casefold() != 'dbo':
                raise ValueError('Model SQL must use flat evidenced aliases')
            alias = source.name.casefold()
            if alias not in by_alias:
                raise ValueError('Physical namespace alias is not registered')
            row = by_alias[alias]; resource = row['resource']
            columns = {c['name'].casefold() for c in resource['columns']}
            if columns != available.get(alias):
                raise ValueError('Complete binding columns must match visible evidence')
            used[alias] = row
    if len(used) > table_budget or sum(len(r['resource']['columns']) + 1 for r in used.values()) > max_schema_records:
        raise ValueError('Namespace evidence budget exceeded')
    resources = [r['resource'] for r in used.values()]
    # A resource may have only one model alias in this frozen catalog.
    catalog = RegisteredNamespaceCatalog(resources)
    validation = tree.copy()

    def rewrite(target, *, executable):
        for scope in traverse_scope(target):
            for source in list(scope.sources.values()):
                if not isinstance(source, exp.Table) or not isinstance(source.this, exp.Identifier):
                    continue
                row = used[source.name.casefold()]; resource = row['resource']
                parts = [resource['database'], resource['schema'], resource['table']]
                if executable and include_servers and row['server'] is not None:
                    parts.insert(0, row['server'])
                quote = lambda v: '[' + v.replace(']', ']]') + ']'
                replacement = sqlglot.parse_one('SELECT 1 FROM ' + '.'.join(map(quote, parts)), read='tsql').args['from_'].this
                replacement.set('alias', source.args.get('alias') or exp.TableAlias(this=source.this.copy()))
                source.replace(replacement)
        return target

    rewrite(validation, executable=False)
    # Parameters are replaced only in the static authorization copy. Actual
    # scalar declarations/escaping are still compiled by FineReport parameters.
    validation = validation.transform(lambda n: exp.Literal.string('__parameter_validation__')
                                      if isinstance(n, exp.Parameter) else n)
    # The normal generation gate validates the actual authored business TOP;
    # this separate wrapper bounds the namespace authorization copy only.
    validation.set('limit', exp.Limit(expression=exp.Literal.number(max_rows)))
    validate_registered_read_only_sql(validation.sql(dialect='tsql', comments=False), max_rows,
                                      catalog, default_database=resources[0]['database'] if resources else 'constant_validation')
    return rewrite(tree, executable=True).sql(dialect='tsql', comments=False)
