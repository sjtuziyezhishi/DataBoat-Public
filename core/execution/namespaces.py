"""Explicit administrator-owned namespace registration for bounded SELECTs.

Registration is captured schema evidence, never model output. SQL sent to the
service is the original string; synthetic names exist only in validation.
"""
from dataclasses import dataclass
import hashlib
import re

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from report_agent.execution.safety import UnsafeQueryError, validate_read_only_preamble
from report_agent.execution.shared_validation import validate_evidenced_read_only_sql
from report_agent.execution.recursive_cte import normalize_tsql_recursive_ctes


@dataclass(frozen=True)
class RegisteredValidation:
    original_sql: str
    validation_sql: str
    schema_refs: tuple[str, ...]
    resource_names: tuple[tuple[str, str, str], ...]
    lineage: object


class RegisteredNamespaceCatalog:
    """Build once from trusted administrator configuration, including all columns."""

    def __init__(self, resources):
        self._entries = {}
        self._types = {}
        for resource in resources:
            key = tuple(self._identifier(resource[k]) for k in ('database', 'schema', 'table'))
            if key[1] != 'dbo' or key in self._entries:
                raise ValueError('only unique dbo resources may be registered')
            if not re.fullmatch(r'[a-fA-F0-9]{64}', resource.get('source_sha256', '')) or not resource.get('provenance'):
                raise ValueError('registration requires source SHA256 and provenance')
            columns = tuple(self._identifier(c['name']) for c in resource['columns'])
            if not columns or len(set(columns)) != len(columns) or any(not c.get('type') for c in resource['columns']):
                raise ValueError('complete unique typed columns required')
            self._entries[key] = columns
            self._types[key]=tuple(c['type'] for c in resource['columns'])

    @staticmethod
    def _identifier(value):
        # Literal catalog components; no qualification or executable fragments.
        if not isinstance(value, str) or not value or not re.fullmatch(r'[^.\[\]\x00-\x1f]+', value):
            raise ValueError('invalid registered identifier')
        return value.casefold()


from report_agent.execution.function_policy import _FUNCTIONS, _STRUCTURAL_FUNCTIONS, validate_registered_functions


def validate_registered_read_only_sql(sql, max_rows, catalog, *, default_database):
    """Authorize exact physical triples then reuse the existing AST/lineage gate.

    Four-part linked server names are rejected. Independently approved linked
    resources must first be resolved by the caller into registered namespaces.
    Projection stars are rejected rather than altering executed projections.
    """
    if not isinstance(catalog, RegisteredNamespaceCatalog):
        raise TypeError('trusted RegisteredNamespaceCatalog required')
    default_database = catalog._identifier(default_database)
    validate_read_only_preamble(sql, allow_set_operations=True)
    try:
        trees = sqlglot.parse(sql, read='tsql')
    except sqlglot.errors.SqlglotError as exc:
        raise UnsafeQueryError('invalid T-SQL') from exc
    if len(trees) != 1 or not isinstance(trees[0], exp.Select):
        raise UnsafeQueryError('exactly one SELECT required')
    tree = normalize_tsql_recursive_ctes(trees[0])
    if any(isinstance(node, (exp.Parameter, exp.Placeholder)) for node in tree.walk()):
        raise UnsafeQueryError('registered execution requires fully bound SQL')
    limit = tree.args.get('limit')
    count = None if limit is None else limit.expression
    if (not isinstance(count, exp.Literal) or not count.is_int
            or not 1 <= int(count.this) <= max_rows
            or limit.args.get('limit_options')):
        raise UnsafeQueryError('finite outer TOP required; PERCENT/TIES forbidden')
    for star in tree.find_all(exp.Star):
        if not isinstance(star.parent, exp.Count):
            raise UnsafeQueryError('projection stars require explicit captured-column expansion')
    validate_registered_functions(tree,raw_sql=sql)
    if any(isinstance(node, exp.Dot) for node in tree.walk()):
        raise UnsafeQueryError('qualified functions and linked servers forbidden')
    # Full physical column qualification is intentionally unsupported: aliases
    # and unqualified columns are resolved by the shared scope-aware gate.
    if any(c.db or c.catalog for c in tree.find_all(exp.Column)):
        raise UnsafeQueryError('use table aliases for qualified column references')
    used = {}
    seen_sources = set()
    names = {n.name.casefold() for n in tree.find_all(exp.Identifier)}
    for scope in traverse_scope(tree):
        for source in scope.sources.values():
            if not isinstance(source, exp.Table) or not isinstance(source.this, exp.Identifier):
                continue
            # Correlated APPLY scopes can expose the same outer Table object.
            # Authorize each physical node before its single validation-only rename.
            if id(source) in seen_sources:
                continue
            seen_sources.add(id(source))
            key = ((source.catalog or default_database).casefold(), (source.db or 'dbo').casefold(), source.name.casefold())
            if key not in catalog._entries:
                raise UnsafeQueryError('physical resource is not registered: ' + '.'.join(key))
            # Scope resolves a CTE to Scope, not Table. A qualified physical
            # source may legitimately share its name with an outer CTE. Its
            # validated copy receives a distinct synthetic name below.
            synthetic = '__registered_' + hashlib.sha256('\0'.join(key).encode()).hexdigest()
            if synthetic in names:
                raise UnsafeQueryError('synthetic namespace collision')
            used[key] = synthetic
            if not source.alias:
                source.set('alias', exp.TableAlias(this=source.this.copy()))
            source.set('this', exp.to_identifier(synthetic))
            source.set('db', exp.to_identifier('dbo'))
            source.set('catalog', None)
    refs = []
    for key, synthetic in sorted(used.items()):
        refs.append('schema:u9:table:dbo.' + synthetic)
        refs.extend('schema:u9:column:dbo.' + synthetic + '.' + c for c in catalog._entries[key])
    # The existing validator requires evidence even for pure constant SELECTs.
    # This unused validation-only schema grants no executed table access.
    if not refs:
        refs = ['schema:u9:table:dbo.__constant_validation', 'schema:u9:column:dbo.__constant_validation.value']
    validation_sql = tree.sql(dialect='tsql')
    lineage = validate_evidenced_read_only_sql(validation_sql, max_rows, 'tsql', refs)
    return RegisteredValidation(sql, validation_sql, tuple(refs), tuple(sorted(used)), lineage)
