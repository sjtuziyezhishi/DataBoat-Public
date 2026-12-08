"""Offline, literal-free structural facts from pinned source sys captures.

This module never imports a transport or executes captured code. Facts describe
code structure only; they neither authorize identifiers nor verify business
mapping, row population, filters, cardinality or procedure execution.
"""
from copy import deepcopy
import hashlib
import json
import logging
from pathlib import Path, PurePosixPath, PureWindowsPath
import re

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from .schema_scope import COLUMN_PREFIX, TABLE_PREFIX, live_schema_contract, table_owner

_PENDING_REASONS = frozenset(('definition_not_parsed', 'unsupported_or_dynamic_code',
    'procedure_or_function_context_partial', 'outside_selected_schema',
    'derived_source_lineage_partial', 'calculated_or_literal_projection_withheld',
    'no_supported_select_scope', 'module_header_identity_mismatch', 'nested_join_scope_withheld'))


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf8')


def _digest(value):
    return hashlib.sha256(_encoded(value)).hexdigest()


def _sha(value):
    if not isinstance(value, str) or not re.fullmatch('[a-f0-9]{64}', value):
        raise ValueError('Static module SHA256 required')
    return value


def _shape(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError('Closed static module fields required')


def _target(value):
    _shape(value, ('database', 'endpoint'))
    if any(not isinstance(v, str) or not v or len(v) > 255 or any(ord(c) < 32 for c in v)
           for v in value.values()):
        raise ValueError('Explicit source metadata target required')
    return dict(value)


def _limit(value, cap):
    if type(value) is not int or not 1 <= value <= cap:
        raise ValueError('Finite static module limit required')
    return value


def _schema(record_catalog, selected_schema_refs, source_catalog_hash, table_budget=20, max_schema_records=5000):
    _sha(source_catalog_hash)
    _limit(table_budget, 20)
    _limit(max_schema_records, 5000)
    if not isinstance(record_catalog, dict) or not record_catalog:
        raise ValueError('Complete formal record catalog required')
    refs = tuple(selected_schema_refs)
    if not refs or len(set(refs)) != len(refs) or not set(refs) <= set(record_catalog):
        raise ValueError('Complete selected schema references required')
    contract = live_schema_contract(record_catalog, refs)
    if not contract or contract['source_catalog_hash'] != source_catalog_hash:
        raise ValueError('Static modules require the bound complete live catalog')
    if contract['table_count'] > table_budget or len(refs) > max_schema_records:
        raise ValueError('Complete schema exceeds static module structure budget')
    if any(not ref.startswith((TABLE_PREFIX, COLUMN_PREFIX)) for ref in refs):
        raise ValueError('Only formal physical schema references are supported')
    return refs


def _relative_capture(root, value):
    if (not isinstance(value, str) or not value or '\\' in value or ':' in value
            or PurePosixPath(value).is_absolute() or PureWindowsPath(value).is_absolute()
            or any(part in ('', '.', '..') for part in value.split('/'))):
        raise ValueError('Capture must be a contained relative path')
    candidate = root.joinpath(*value.split('/'))
    current = root
    for part in value.split('/'):
        current = current/part
        if current.is_symlink():
            raise ValueError('Symlink capture paths are not supported')
    if not candidate.resolve().is_relative_to(root.resolve()) or not candidate.is_file():
        raise ValueError('Capture path escapes the private manifest directory')
    return candidate


def _load_capture(root, spec, target):
    _shape(spec, ('capture_file', 'capture_sha256', 'definition_sha256', 'schema', 'name', 'object_type'))
    for key in ('schema', 'name'):
        value = spec[key]
        if not isinstance(value, str) or not 1 <= len(value) <= 128 or any(ord(c) < 32 for c in value):
            raise ValueError('Explicit captured module identity required')
    if spec['schema'] != 'dbo' or spec['object_type'] not in ('V', 'P', 'FN', 'IF', 'TF'):
        raise ValueError('Unsupported source module identity')
    _sha(spec['capture_sha256'])
    _sha(spec['definition_sha256'])
    path = _relative_capture(root, spec['capture_file'])
    if path.stat().st_size > 1_048_576:
        raise ValueError('Static module capture byte budget exceeded')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != spec['capture_sha256']:
        raise ValueError('Static module capture fingerprint changed')
    try:
        capture = json.loads(raw.decode('utf-8-sig'))
    except (ValueError, UnicodeError) as error:
        raise ValueError('Invalid private source module capture') from None
    _shape(capture, ('state', 'database', 'schema', 'name', 'object_type', 'definition',
        'definition_bytes', 'definition_sha256', 'identity', 'query_sha256',
        'definition_executed', 'database_modified', 'verification_scope'))
    if (capture['state'] != 'measured' or capture['definition_executed'] is not False
            or capture['database_modified'] is not False
            or any(capture[k] != spec[k] for k in ('schema', 'name', 'object_type', 'definition_sha256'))
            or capture['database'] != target['database']):
        raise ValueError('Source capture identity or execution boundary mismatch')
    identity = capture['identity']
    if (not isinstance(identity, dict) or set(identity) - {'connected', 'database', 'metadata_database', 'endpoint', 'access_path'}
            or identity.get('connected') is not True
            or identity.get('metadata_database', identity.get('database')) != target['database']
            or identity.get('endpoint') != target['endpoint']):
        raise ValueError('Source metadata endpoint identity mismatch')
    _sha(capture['query_sha256'])
    definition = capture['definition']
    if not isinstance(definition, str):
        raise ValueError('Captured source definition required')
    definition_raw = definition.encode('utf-16-le')
    if (type(capture['definition_bytes']) is not int or len(definition_raw) != capture['definition_bytes']
            or len(definition_raw) > 1_048_576
            or hashlib.sha256(definition_raw).hexdigest() != spec['definition_sha256']):
        raise ValueError('Source definition fingerprint or length mismatch')
    return capture


def _extract(capture, spec, refs):
    """Whitelist data fields, never serialize an AST or its SQL rendering."""
    known = {ref.casefold(): ref for ref in refs}
    module_id = 'static-module:'+spec['capture_sha256']
    facts = {}
    pending = set()
    logger = logging.getLogger('sqlglot')
    disabled = logger.disabled
    try:
        # The parser's unsupported-command warning includes raw SQL text.
        logger.disabled = True
        trees = sqlglot.parse(capture['definition'], read='tsql')
    except (sqlglot.errors.SqlglotError, ValueError, RecursionError):
        trees = []
        pending.add('definition_not_parsed')
    finally:
        logger.disabled = disabled
    if not trees or any(tree is not None and tree.find(exp.Command) for tree in trees):
        pending.add('unsupported_or_dynamic_code')
    if capture['object_type'] != 'V':
        # A parsed fragment of a procedure is never a complete control-flow or
        # dynamic dependency analysis, even if no Command node was returned.
        pending.add('procedure_or_function_context_partial')

    def physical(table):
        if not isinstance(table, exp.Table) or table.catalog or (table.db and table.db.casefold() != 'dbo'):
            return None
        return known.get((TABLE_PREFIX+'dbo.'+table.name).casefold())

    def add(kind, schema_refs, withheld):
        physical_refs = sorted(set(schema_refs))
        if not physical_refs or not set(physical_refs) <= set(refs):
            pending.add('outside_selected_schema')
            return
        value = {'kind': kind, 'module_id': module_id, 'schema_refs': physical_refs,
            'context_has_withheld_literals': bool(withheld), 'business_verified': False}
        value['fact_id'] = 'static-module-fact:'+_digest(value)
        facts[value['fact_id']] = value

    scope_count = 0
    for tree in trees:
        if tree is None:
            continue
        try:
            scopes = list(traverse_scope(tree) or [])
        except (sqlglot.errors.SqlglotError, ValueError, AttributeError, RecursionError):
            pending.add('definition_not_parsed')
            continue
        outer_view_select = None
        if capture['object_type'] == 'V':
            if (isinstance(tree, exp.Create) and str(tree.args.get('kind')).upper() == 'VIEW'
                    and isinstance(tree.this, exp.Table) and not tree.this.catalog
                    and (tree.this.db or 'dbo').casefold() == spec['schema'].casefold()
                    and tree.this.name.casefold() == spec['name'].casefold()
                    and isinstance(tree.expression, exp.Select)):
                outer_view_select = tree.expression
            else:
                pending.add('module_header_identity_mismatch')
        for scope in scopes:
            if not isinstance(scope.expression, exp.Select):
                continue
            scope_count += 1
            withheld = any(isinstance(node, (exp.Literal, exp.National)) for node in scope.expression.walk())
            sources = {alias.casefold(): source for alias, source in scope.sources.items()}
            physical_sources = {alias: physical(source) for alias, source in sources.items() if isinstance(source, exp.Table)}
            if any(value is None for value in physical_sources.values()):
                pending.add('outside_selected_schema')
            if any(not isinstance(source, exp.Table) for source in sources.values()):
                pending.add('derived_source_lineage_partial')
            for owner in physical_sources.values():
                if owner:
                    add('dependency', (owner,), withheld)

            def column_ref(column):
                if not isinstance(column, exp.Column):
                    return None
                alias = column.table.casefold()
                if not alias and len(sources) == 1:
                    alias = next(iter(sources))
                owner = physical_sources.get(alias)
                if not owner:
                    return None
                value = known.get((COLUMN_PREFIX+owner[len(TABLE_PREFIX):]+'.'+column.name).casefold())
                if value is None:
                    pending.add('outside_selected_schema')
                return value

            for join in scope.expression.args.get('joins', []):
                condition = join.args.get('on')
                if condition is None or condition.find(exp.Or):
                    continue
                # Nested query aliases belong to their own scope. Resolving an
                # inner equality against these outer sources invents a join.
                if condition.find(exp.Select) is not None:
                    pending.add('nested_join_scope_withheld')
                    continue
                for equal in condition.find_all(exp.EQ):
                    left, right = column_ref(equal.this), column_ref(equal.expression)
                    if left and right:
                        add('column_equality', (left, right, table_owner(left), table_owner(right)), withheld)
            if scope.expression is outer_view_select:
                for projection in scope.expression.expressions:
                    value = projection.this if isinstance(projection, exp.Alias) else projection
                    source = column_ref(value)
                    target = known.get((COLUMN_PREFIX+spec['schema']+'.'+spec['name']+'.'+projection.alias_or_name).casefold())
                    if source and target:
                        add('field_projection', (source, target, table_owner(source), table_owner(target)), withheld)
                    elif not isinstance(value, exp.Column):
                        pending.add('calculated_or_literal_projection_withheld')
    if not scope_count:
        pending.add('no_supported_select_scope')
    module = {'module_id': module_id, 'object_type': spec['object_type'],
        'capture_sha256': spec['capture_sha256'], 'definition_sha256': spec['definition_sha256'],
        'parse_state': 'partial' if pending else 'structural_only', 'pending_reasons': sorted(pending),
        'literal_values_withheld': True, 'fact_ids': sorted(facts)}
    return module, list(facts.values())


def prepare_static_module_evidence(manifest_file, *, expected_manifest_sha256, record_catalog,
        selected_schema_refs, source_catalog_hash, target_identity, table_budget=20,
        max_schema_records=5000, max_facts=200, max_output_bytes=65536):
    """Prepare one dataset's closed facts from private source-only captures.

    Caller must project this result only to generation roles, and apply the
    existing final prompt 1 MiB character/UTF-8 gate. No other model call is added.
    All table/column records remain intact; facts consume additional records.
    """
    refs = _schema(record_catalog, selected_schema_refs, source_catalog_hash, table_budget, max_schema_records)
    _limit(max_facts, 200)
    _limit(max_output_bytes, 65536)
    target = _target(target_identity)
    path = Path(manifest_file).resolve()
    if not path.is_file() or path.stat().st_size > 65536:
        raise ValueError('Finite private module manifest required')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != _sha(expected_manifest_sha256):
        raise ValueError('Source module manifest fingerprint changed')
    try:
        manifest = json.loads(raw.decode('utf-8-sig'))
    except (ValueError, UnicodeError):
        raise ValueError('Invalid private module manifest') from None
    _shape(manifest, ('version', 'origin', 'target_identity', 'definition_executed', 'business_rows_read', 'database_modified', 'modules'))
    if (type(manifest['version']) is not int or manifest['version'] != 1
            or manifest['origin'] != 'readonly-sys-module-capture'
            or _target(manifest['target_identity']) != target
            or any(manifest[k] is not False for k in ('definition_executed', 'business_rows_read', 'database_modified'))
            or not isinstance(manifest['modules'], list) or not 1 <= len(manifest['modules']) <= 20):
        raise ValueError('Source-only static module manifest required')
    modules = []
    facts = []
    seen = set()
    for spec in manifest['modules']:
        capture = _load_capture(path.parent, spec, target)
        if spec['capture_sha256'] in seen:
            raise ValueError('Duplicate source module capture')
        seen.add(spec['capture_sha256'])
        module, rows = _extract(capture, spec, refs)
        modules.append(module)
        facts.extend(rows)
    if len(facts) > max_facts or len(refs)+len(facts) > max_schema_records:
        raise ValueError('Static facts plus complete schema exceed structure budget')
    result = {'version': 1, 'origin': 'static-source-code-evidence',
        'state': 'partial' if any(m['pending_reasons'] for m in modules) else 'structural_only',
        'source_catalog_hash': source_catalog_hash, 'source_manifest_sha256': expected_manifest_sha256,
        'target_identity_sha256': _digest(target), 'selected_schema_refs_sha256': _digest(sorted(refs)),
        'selected_table_count': sum(ref.startswith(TABLE_PREFIX) for ref in refs),
        'complete_schema_record_count': len(refs), 'structure_record_count': len(refs)+len(facts),
        'modules': modules, 'facts': sorted(facts, key=lambda row: row['fact_id']),
        'definition_executed': False, 'business_verified': False, 'live_cardinality_verified': False,
        'dependency_completeness_verified': False}
    result['bundle_sha256'] = _digest(result)
    if len(_encoded(result)) > max_output_bytes:
        raise ValueError('Static module output byte budget exceeded')
    return result


def validated_static_module_refs(bundle, *, record_catalog, selected_schema_refs, source_catalog_hash):
    """Validate typed supporting IDs; never return new physical authorizations."""
    refs = _schema(record_catalog, selected_schema_refs, source_catalog_hash)
    _shape(bundle, ('version', 'origin', 'state', 'source_catalog_hash', 'source_manifest_sha256',
        'target_identity_sha256', 'selected_schema_refs_sha256', 'selected_table_count',
        'complete_schema_record_count', 'structure_record_count', 'modules', 'facts',
        'definition_executed', 'business_verified', 'live_cardinality_verified',
        'dependency_completeness_verified', 'bundle_sha256'))
    canonical = {key: value for key, value in bundle.items() if key != 'bundle_sha256'}
    if (_sha(bundle['bundle_sha256']) != _digest(canonical) or bundle['source_catalog_hash'] != source_catalog_hash
            or bundle['selected_schema_refs_sha256'] != _digest(sorted(refs))
            or bundle['version'] != 1 or bundle['origin'] != 'static-source-code-evidence'
            or bundle['state'] not in ('partial', 'structural_only')
            or any(bundle[k] is not False for k in ('definition_executed', 'business_verified', 'live_cardinality_verified', 'dependency_completeness_verified'))
            or not isinstance(bundle['facts'], list) or len(bundle['facts']) > 200
            or not isinstance(bundle['modules'], list) or not 1 <= len(bundle['modules']) <= 20
            or bundle['complete_schema_record_count'] != len(refs)
            or bundle['structure_record_count'] != len(refs)+len(bundle['facts'])
            or bundle['structure_record_count'] > 5000
            or bundle['selected_table_count'] != sum(ref.startswith(TABLE_PREFIX) for ref in refs)
            or len(_encoded(bundle)) > 65536):
        raise ValueError('Static module bundle provenance or budget mismatch')
    for key in ('source_manifest_sha256', 'target_identity_sha256'):
        _sha(bundle[key])
    module_ids = set()
    for module in bundle['modules']:
        _shape(module, ('module_id', 'object_type', 'capture_sha256', 'definition_sha256',
            'parse_state', 'pending_reasons', 'literal_values_withheld', 'fact_ids'))
        if (module['module_id'] != 'static-module:'+_sha(module['capture_sha256'])
                or module['module_id'] in module_ids or module['object_type'] not in ('V', 'P', 'FN', 'IF', 'TF')
                or module['literal_values_withheld'] is not True
                or not isinstance(module['pending_reasons'], list)
                or any(not isinstance(reason, str) or reason not in _PENDING_REASONS for reason in module['pending_reasons'])
                or module['pending_reasons'] != sorted(set(module['pending_reasons']))
                or module['parse_state'] != ('partial' if module['pending_reasons'] else 'structural_only')
                or not isinstance(module['fact_ids'], list)):
            raise ValueError('Invalid static module identity')
        _sha(module['definition_sha256'])
        module_ids.add(module['module_id'])
    if bundle['state'] != ('partial' if any(m['pending_reasons'] for m in bundle['modules']) else 'structural_only'):
        raise ValueError('Static module pending state mismatch')
    identities = set()
    for fact in bundle['facts']:
        _shape(fact, ('kind', 'module_id', 'schema_refs', 'context_has_withheld_literals', 'business_verified', 'fact_id'))
        canonical_fact = {key: value for key, value in fact.items() if key != 'fact_id'}
        if (fact['fact_id'] != 'static-module-fact:'+_digest(canonical_fact)
                or fact['fact_id'] in identities or fact['module_id'] not in module_ids
                or fact['kind'] not in ('dependency', 'field_projection', 'column_equality')
                or not isinstance(fact['schema_refs'], list) or not fact['schema_refs']
                or any(not isinstance(ref, str) for ref in fact['schema_refs'])
                or fact['schema_refs'] != sorted(set(fact['schema_refs']))
                or not set(fact['schema_refs']) <= set(refs)
                or type(fact['context_has_withheld_literals']) is not bool or fact['business_verified'] is not False):
            raise ValueError('Static module fact exceeds its frozen schema')
        columns = [ref for ref in fact['schema_refs'] if ref.startswith(COLUMN_PREFIX)]
        owners = {table_owner(ref) for ref in columns}
        if ((fact['kind'] == 'dependency' and (len(fact['schema_refs']) != 1 or columns))
                or (fact['kind'] != 'dependency' and (len(columns) != 2
                    or set(fact['schema_refs']) != set(columns) | owners))):
            raise ValueError('Static module fact structure mismatch')
        identities.add(fact['fact_id'])
    for module in bundle['modules']:
        if module['fact_ids'] != sorted(f['fact_id'] for f in bundle['facts'] if f['module_id'] == module['module_id']):
            raise ValueError('Static module fact membership mismatch')
    return identities


def project_static_module_evidence(bundle, *, record_catalog, original_schema_refs,
        selected_schema_refs, source_catalog_hash):
    """Shrink an already validated bundle without restoring any dropped fields.

    The original candidate closure is checked before filtering so a malformed
    fact cannot be hidden by selecting a narrower Expert scope. Neither the
    original bundle nor retained fact identities are changed.
    """
    original_refs = tuple(original_schema_refs)
    validated_static_module_refs(bundle, record_catalog=record_catalog,
        selected_schema_refs=original_refs, source_catalog_hash=source_catalog_hash)
    selected_refs = tuple(selected_schema_refs)
    if not set(selected_refs).issubset(original_refs):
        raise ValueError('Static module projection must be a subset; expansion is forbidden')
    _schema(record_catalog, selected_refs, source_catalog_hash)
    selected = set(selected_refs)
    result = deepcopy(bundle)
    result['facts'] = [fact for fact in result['facts'] if set(fact['schema_refs']).issubset(selected)]
    for module in result['modules']:
        fact_ids = sorted(fact['fact_id'] for fact in result['facts'] if fact['module_id'] == module['module_id'])
        if set(module['fact_ids']) - set(fact_ids):
            module['pending_reasons'] = sorted(set(module['pending_reasons']) | {'outside_selected_schema'})
        module['fact_ids'] = fact_ids
        module['parse_state'] = 'partial' if module['pending_reasons'] else 'structural_only'
    result['state'] = 'partial' if any(module['pending_reasons'] for module in result['modules']) else 'structural_only'
    result['selected_schema_refs_sha256'] = _digest(sorted(selected_refs))
    result['selected_table_count'] = sum(ref.startswith(TABLE_PREFIX) for ref in selected_refs)
    result['complete_schema_record_count'] = len(selected_refs)
    result['structure_record_count'] = len(selected_refs)+len(result['facts'])
    result['bundle_sha256'] = _digest({key: value for key, value in result.items() if key != 'bundle_sha256'})
    validated_static_module_refs(result, record_catalog=record_catalog,
        selected_schema_refs=selected_refs, source_catalog_hash=source_catalog_hash)
    return result
