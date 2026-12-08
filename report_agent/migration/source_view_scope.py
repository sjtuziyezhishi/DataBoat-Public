"""Pinned administrator source-view scopes; no model, transport or SQL execution.

Only complete, same-dbo V dependency closures may seed formal retrieval. A name
in this file is a requested scope, never permission to invent missing metadata.
"""
import hashlib
import json
import logging
from pathlib import Path, PurePosixPath, PureWindowsPath
import re

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope

from report_agent.evidence.index import NormalizedEvidenceIndex
from report_agent.evidence.schema_scope import (
    TABLE_PREFIX, COLUMN_PREFIX, complete_table_refs, model_record_catalog, live_schema_contract,
)
from report_agent.evidence.static_modules import _load_capture, _relative_capture
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog
from report_agent.execution.function_policy import validate_registered_functions


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _shape(value, fields):
    if not isinstance(value, dict) or set(value) != set(fields):
        raise ValueError('Invalid source view scope fields')


def _pin(value):
    if not isinstance(value, str) or not re.fullmatch('[a-f0-9]{64}', value):
        raise ValueError('Source view scope SHA256 required')
    return value


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key: '+key)
        result[key] = value
    return result


def _decode(raw):
    def invalid(value):
        raise ValueError('Non-finite source scope number')
    return json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique, parse_constant=invalid)


def _name(value):
    if not isinstance(value, str) or not re.fullmatch(r'dbo\.[A-Za-z_][A-Za-z0-9_]{0,127}', value):
        raise ValueError('Explicit simple dbo source view/table name required')
    return value


def _names(values):
    if not isinstance(values, list) or not values:
        raise ValueError('Explicit nonempty view/table list required')
    for value in values:
        _name(value)
    if len({value.casefold() for value in values}) != len(values):
        raise ValueError('Duplicate source view/table name')
    return values


class _Pending(Exception):
    def __init__(self, reason, table_ref=None, column_ref=None):
        self.reason, self.table_ref, self.column_ref = reason, table_ref, column_ref
        super().__init__(reason)


def _capture_path(root, value):
    """Separate an unavailable contained file from an invalid/escaping path."""
    if (not isinstance(value,str) or not value or '\\' in value or ':' in value
            or PurePosixPath(value).is_absolute() or PureWindowsPath(value).is_absolute()
            or any(part in ('','.','..') for part in value.split('/'))):
        raise ValueError('Capture must be a contained relative path')
    current = root
    for part in value.split('/'):
        current = current/part
        if current.is_symlink():
            raise ValueError('Symlink capture paths are not supported')
    if not current.resolve().is_relative_to(root.resolve()):
        raise ValueError('Capture escapes private module manifest')
    if not current.exists():
        raise FileNotFoundError('Pinned source module capture is unavailable')
    return _relative_capture(root,value)


def _view_scopes(capture, name):
    if capture['object_type'] != 'V':
        raise _Pending('source_view_scope_non_view_module', TABLE_PREFIX+name)
    logger = logging.getLogger('sqlglot'); disabled = logger.disabled
    try:
        logger.disabled = True
        trees = [tree for tree in sqlglot.parse(capture['definition'], read='tsql') if tree is not None]
        if len(trees) != 1:
            raise ValueError('Single view definition required')
        tree = trees[0]
        header = tree.this
        if (not isinstance(tree, exp.Create) or str(tree.args.get('kind')).upper() != 'VIEW'
                or not isinstance(header, exp.Table) or header.catalog
                or (header.db or 'dbo').casefold() != 'dbo' or ('dbo.'+header.name).casefold() != name.casefold()
                or not isinstance(tree.expression, exp.Select)):
            raise ValueError('View header mismatch or unsupported definition')
        if any(isinstance(node, (exp.Command, exp.DML, exp.Into)) for node in tree.expression.walk()):
            raise ValueError('Dynamic or executable module code')
        validate_registered_functions(tree.expression,raw_sql=capture['definition'])
        scopes = list(traverse_scope(tree.expression) or [])
        if not scopes:
            raise ValueError('View has no supported SELECT scope')
        return scopes
    except (ValueError, TypeError, AttributeError, RecursionError, sqlglot.errors.SqlglotError):
        raise _Pending('source_view_scope_unsupported_definition', TABLE_PREFIX+name) from None
    finally:
        logger.disabled = disabled


def load_source_view_scope(config, base, *, module_config, index, source_sha256, report_id,
        dataset_ids, table_budget=20, max_schema_records=5000):
    """Return verified seed table refs or explicit Manager-only pending requests.

    Fingerprint/configuration conflicts are hard failures. A pinned but incomplete
    source graph returns pending and never contributes retrieval authorizations.
    """
    if config is None:
        return None
    _shape(config, ('file', 'sha256'))
    _pin(config['sha256']); _pin(source_sha256)
    if not isinstance(report_id, str) or not report_id.strip():
        raise ValueError('Explicit source view scope report identity required')
    if (not isinstance(dataset_ids, (list, tuple, set)) or not dataset_ids
            or any(not isinstance(value, str) or not value for value in dataset_ids)
            or len(set(dataset_ids)) != len(dataset_ids)):
        raise ValueError('Exact top-level dataset identities required')
    for value, cap in ((table_budget, 20), (max_schema_records, 5000)):
        if type(value) is not int or not 1 <= value <= cap:
            raise ValueError('Finite source view scope budget required')
    if not isinstance(index, NormalizedEvidenceIndex):
        raise ValueError('Frozen formal evidence index required')
    NormalizedEvidenceIndex.from_dict(index.to_dict())
    base = Path(base).resolve(); snapshots = {}

    def read(path, pin, limit):
        with path.open('rb') as stream:
            raw = stream.read(limit+1)
        if len(raw) > limit or _sha(raw) != pin:
            raise ValueError('Source view scope file fingerprint or byte budget mismatch')
        _decode(raw)  # reject duplicate keys even in captures loaded below
        snapshots[path] = (pin,limit)
        return raw

    def path(value):
        if not isinstance(value, str) or not value or '\0' in value:
            raise ValueError('Explicit source view scope file path required')
        return (base/value).resolve()

    scope_path = path(config['file'])
    scope = _decode(read(scope_path, config['sha256'], 65536))
    _shape(scope, ('version', 'report_id', 'source_sha256', 'index_hash', 'datasets'))
    if (type(scope['version']) is not int or scope['version'] != 1 or scope['report_id'] != report_id
            or scope['source_sha256'] != source_sha256 or scope['index_hash'] != index.index_hash):
        raise ValueError('Source view scope identity or index fingerprint mismatch')
    declared = scope['datasets']
    if not isinstance(declared, dict) or not declared or not set(declared) <= set(dataset_ids):
        raise ValueError('Source view scope dataset identity mismatch')
    for spec in declared.values():
        _shape(spec, ('views', 'tables')); _names(spec['views']); _names(spec['tables'])
    _shape(module_config, ('manifest_file', 'manifest_sha256', 'target_identity'))
    _pin(module_config['manifest_sha256'])
    target = module_config['target_identity']
    _shape(target, ('database', 'endpoint'))
    if any(not isinstance(value, str) or not value or len(value)>255 or any(ord(c)<32 for c in value) for value in target.values()):
        raise ValueError('Source module target identity required')
    manifest_path = path(module_config['manifest_file'])
    manifest = _decode(read(manifest_path, module_config['manifest_sha256'], 65536))
    _shape(manifest, ('version','origin','target_identity','definition_executed','business_rows_read','database_modified','modules'))
    if (type(manifest['version']) is not int or manifest['version']!=1
            or manifest['origin']!='readonly-sys-module-capture' or manifest['target_identity']!=target
            or any(manifest[key] is not False for key in ('definition_executed','business_rows_read','database_modified'))
            or not isinstance(manifest['modules'],list) or not 1<=len(manifest['modules'])<=20):
        raise ValueError('Pinned source-only module manifest required')
    captures = {}; capture_fingerprints = []; seen = set()
    for spec in manifest['modules']:
        if not isinstance(spec,dict):
            raise ValueError('Explicit module capture specification required')
        capture_path = _capture_path(manifest_path.parent, spec.get('capture_file'))
        raw = read(capture_path, _pin(spec.get('capture_sha256')), 1048576)
        capture = _load_capture(manifest_path.parent, spec, target)
        name = 'dbo.'+capture['name']; key = name.casefold()
        if key in captures or spec['capture_sha256'] in seen:
            raise ValueError('Ambiguous source module capture identity')
        seen.add(spec['capture_sha256']); captures[key] = capture
        capture_fingerprints.append({'name':name, 'capture_file':spec['capture_file'],
            'capture_sha256':_sha(raw), 'definition_sha256':capture['definition_sha256']})
    all_refs = tuple(record.ref_id for record in index.records)
    refs = {ref.casefold():ref for ref in all_refs}
    records = {record.ref_id:record for record in index.records}
    object_types = index.config.get('object_types', {})
    if not isinstance(object_types,dict):
        object_types = {}
    required_tables = {}; errors = {}; requests = []; summaries = {}
    for dataset_id, spec in declared.items():
        closure = set(); failures = []; scopes_by_name = {}; visited = set(); visiting = set()

        def pending(reason, table_ref=None, column_ref=None):
            value = {'dataset_id':dataset_id, 'reason_code':reason, 'owner':'framework_manager', 'requires_company_answer':False}
            if table_ref: value['table_ref'] = table_ref
            if column_ref: value['column_ref'] = column_ref
            if value not in requests: requests.append(value)
            if reason not in failures: failures.append(reason)

        def visit(name, root=False):
            requested_ref = TABLE_PREFIX+name
            table_ref = refs.get(requested_ref.casefold(), requested_ref)
            closure.add(table_ref)
            key = name.casefold()
            if key in visiting:
                pending('source_view_scope_dependency_cycle', table_ref); return
            if key in visited: return
            visited.add(key)
            if table_ref not in records:
                pending('source_view_scope_table_metadata_missing', table_ref)
            kind = object_types.get(table_ref)
            capture = captures.get(key)
            if root and capture is None:
                pending('source_view_scope_view_definition_missing', table_ref); return
            if capture is None and kind == 'table': return
            if capture is None:
                pending('source_view_scope_view_definition_missing' if kind=='view' else 'source_view_scope_object_type_unknown', table_ref); return
            if kind != 'view':
                pending('source_view_scope_module_catalog_type_mismatch', table_ref); return
            visiting.add(key)
            try:
                scopes = _view_scopes(capture, name); scopes_by_name[key] = scopes
                for item in scopes:
                    for source in item.sources.values():
                        if isinstance(source, Scope): continue
                        if (not isinstance(source,exp.Table) or not isinstance(source.this,exp.Identifier)
                                or source.catalog or source.db and source.db.casefold()!='dbo'):
                            raise _Pending('source_view_scope_unsupported_dependency', table_ref)
                        dep = 'dbo.'+source.name
                        try: _name(dep)
                        except ValueError: raise _Pending('source_view_scope_unsupported_dependency', table_ref)
                        visit(dep)
            except _Pending as error:
                pending(error.reason, error.table_ref, error.column_ref)
            finally:
                visiting.discard(key)

        for name in spec['views']: visit(name, root=True)
        if {name.casefold() for name in spec['tables']} != {ref[len(TABLE_PREFIX):].casefold() for ref in closure}:
            pending('source_view_scope_administrator_closure_mismatch')
        # Check physical references only against actual full families. Derived
        # outputs are scoped relations; they never register a new physical table.
        def source_columns(source, seen=()):
            if isinstance(source,exp.Table) and isinstance(source.this,exp.Identifier):
                owner = refs.get((TABLE_PREFIX+'dbo.'+source.name).casefold())
                return {record.name.casefold() for record in index.records if record.parent_ref==owner} if owner else None
            if not isinstance(source,Scope) or id(source) in seen or not isinstance(source.expression,exp.Select):
                return None
            result = set()
            for projection in source.expression.expressions:
                if projection.is_star:
                    if isinstance(projection,exp.Column) and projection.table:
                        selected = [value for alias,value in source.sources.items() if alias.casefold()==projection.table.casefold()]
                    else:
                        selected = list(source.sources.values())
                    if not selected: return None
                    for child in selected:
                        names = source_columns(child,seen+(id(source),))
                        if names is None: return None
                        result.update(names)
                elif projection.alias_or_name:
                    result.add(projection.alias_or_name.casefold())
                else:
                    return None
            return result

        for module_key,module_scopes in scopes_by_name.items():
            capture = captures[module_key]
            owner = refs.get((TABLE_PREFIX+'dbo.'+capture['name']).casefold())
            outer = module_scopes[-1].expression
            # These names are only a consistency check against independently
            # captured V metadata. Stars/unknown outputs never create columns.
            if isinstance(outer,exp.Select) and all(not projection.is_star and projection.alias_or_name for projection in outer.expressions):
                outputs = [projection.alias_or_name for projection in outer.expressions]
                if len({name.casefold() for name in outputs})!=len(outputs):
                    pending('source_view_scope_ambiguous_view_outputs',owner)
                if owner:
                    columns = {record.name.casefold() for record in index.records if record.parent_ref==owner}
                    for name in outputs:
                        if name.casefold() not in columns:
                            pending('source_view_scope_view_output_metadata_missing',owner,
                                COLUMN_PREFIX+'dbo.'+capture['name']+'.'+name)
                    if columns-{name.casefold() for name in outputs}:
                        pending('source_view_scope_view_output_metadata_mismatch',owner)
            for item in module_scopes:
                for column in item.columns:
                    if column.is_star: continue
                    sources = item.sources
                    if column.table:
                        source = next((value for alias,value in sources.items() if alias.casefold()==column.table.casefold()), None)
                        parent = item.parent
                        while source is None and parent is not None:
                            source = next((value for alias,value in parent.sources.items() if alias.casefold()==column.table.casefold()), None)
                            parent = parent.parent
                        candidates = [source] if source is not None else []
                    else:
                        candidates = list(sources.values())
                    physical = [value for value in candidates if isinstance(value,exp.Table) and isinstance(value.this,exp.Identifier)]
                    if len(physical)==1 and len(candidates)==1:
                        source = physical[0]; table_ref = refs.get((TABLE_PREFIX+'dbo.'+source.name).casefold())
                        column_ref = COLUMN_PREFIX+'dbo.'+source.name+'.'+column.name
                        if table_ref and column_ref.casefold() not in refs:
                            pending('source_view_scope_column_metadata_missing', table_ref, column_ref)
                    else:
                        available = [source_columns(value) for value in candidates]
                        if (not candidates or any(value is None for value in available)
                                or sum(column.name.casefold() in value for value in available)!=1):
                            capture = captures[module_key]
                            pending('source_view_scope_unresolved_column',TABLE_PREFIX+'dbo.'+capture['name'])
        selected_refs = ()
        if len(closure)>table_budget:
            pending('source_view_scope_table_budget_exceeded')
        if not failures:
            try:
                selected_refs = complete_table_refs(all_refs, closure)
                catalog = model_record_catalog(index, selected_refs)
                contract = live_schema_contract(catalog, selected_refs)
                if not contract: raise ValueError('Live complete metadata required')
                if len(selected_refs)>max_schema_records:
                    raise _Pending('source_view_scope_schema_budget_exceeded')
            except _Pending as error:
                pending(error.reason)
            except (ValueError,TypeError,KeyError):
                pending('source_view_scope_incomplete_live_metadata')
        bindings = index.config.get('physical_namespace_bindings')
        if not failures and bindings is not None:
            try:
                if not isinstance(bindings,list): raise ValueError('Explicit namespace bindings required')
                aliases = {}
                for binding in bindings:
                    _shape(binding, ('alias','resource','server'))
                    alias = binding['alias']
                    if not isinstance(alias,str) or alias.casefold() in aliases: raise ValueError('Ambiguous namespace alias')
                    server = binding['server']
                    if server is not None and (not isinstance(server,str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,127}',server)):
                        raise ValueError('Invalid pinned namespace server')
                    aliases[alias.casefold()] = binding
                for table_ref in closure:
                    name = table_ref[len(TABLE_PREFIX+'dbo.'):]
                    binding = aliases[name.casefold()]; resource = binding['resource']
                    RegisteredNamespaceCatalog([resource])
                    if (resource['database']!=target['database'] or resource['schema']!='dbo'
                            or resource['table'].casefold()!=name.casefold()):
                        raise ValueError('Namespace target identity mismatch')
                    visible = {record.name.casefold():record for record in index.records if record.parent_ref==table_ref}
                    if {column['name'].casefold() for column in resource['columns']}!=set(visible): raise ValueError('Truncated binding columns')
                    for column in resource['columns']:
                        record = visible[column['name'].casefold()]
                        typed = re.fullmatch(re.escape(record.name)+r'\s*\((.+)\)',record.display_name,re.I)
                        if typed and typed.group(1).casefold()!=column['type'].casefold(): raise ValueError('Namespace column type mismatch')
            except (ValueError,TypeError,KeyError,AttributeError):
                pending('source_view_scope_namespace_binding_mismatch')
        summary = {'state':'pending' if failures else 'ready', 'required_table_refs':sorted(closure),
            'table_count':len(closure), 'schema_record_count':len(selected_refs),
            'dependency_closure_verified':not failures, 'business_approved':False,
            'definition_executed':False, 'database_accessed':False, 'model_calls':0}
        if failures:
            errors[dataset_id] = failures[0]; summary['reason_codes'] = failures
        else:
            required_tables[dataset_id] = sorted(closure)
        summaries[dataset_id] = summary
    for filename, (pin,limit) in snapshots.items():
        with filename.open('rb') as stream:
            raw = stream.read(limit+1)
        if len(raw)>limit or _sha(raw) != pin:
            raise ValueError('Source view scope input changed during preparation')
    return {'fingerprints':{'scope_sha256':config['sha256'], 'source_sha256':source_sha256,
        'index_hash':index.index_hash, 'module_manifest_sha256':module_config['manifest_sha256'],
        'captures':capture_fingerprints}, 'required_tables':required_tables, 'errors':errors,
        'metadata_requests':requests, 'summary':{'datasets':summaries}}
