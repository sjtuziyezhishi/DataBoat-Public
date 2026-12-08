"""Source-only catalog over explicitly approved existing SQL Server namespaces.

The model uses flat registered aliases. Metadata is fixed and bounded; samples
reuse registered namespace/column/function authorization. No server objects,
connections, permissions, credentials or report answers are created or exported.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from decimal import Decimal
from datetime import date, datetime
import hashlib
import json
import re

import sqlglot
from sqlglot import exp

from .registered_native import RegisteredNativeReadonlyTransport
from .registered_catalog import probe_registered_columns
from .linked_columns import probe_linked_columns
from .routed_runtime import build_routed_runtime
from .preview_protocol import parse_preview_packet
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog
from report_agent.reporting.namespace_binding import bind_physical_namespaces


def _ident(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}', value):
        raise ValueError('Explicit simple namespace identifier required')
    return value


def _json_preview(value):
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, float):
        return {'physical_type': 'float', 'ieee_hex': value.hex()}
    if isinstance(value, bytes):
        return {'physical_type': 'bytes', 'hex': value.hex()}
    if isinstance(value, list):
        return [_json_preview(v) for v in value]
    if isinstance(value, dict):
        return {k: _json_preview(v) for k, v in value.items()}
    raise ValueError('Unsupported native preview value')


class CompositeCatalogTransport:
    def __init__(self, config, *, root_transport=None, data_factory=None):
        required = {'kind', 'profiles_file', 'profile_id', 'database', 'expected_address', 'namespaces'}
        if (not isinstance(config, dict) or set(config) != required or
                config['kind'] != 'registered_composite_catalog_v1'):
            raise ValueError('Closed composite catalog configuration required')
        for key in ['profiles_file', 'profile_id', 'expected_address']:
            if not isinstance(config[key], str) or not config[key] or '\0' in config[key]:
                raise ValueError('Explicit private service identity required')
        if not re.fullmatch(r'[A-Za-z0-9_.:\-]{1,255}', config['expected_address']):
            raise ValueError('Invalid service endpoint identifier')
        _ident(config['database'])
        sources = config['namespaces']
        if not isinstance(sources, list) or not 1 <= len(sources) <= 8:
            raise ValueError('Finite administrator namespace list required')
        seen = set()
        for ns in sources:
            if (not isinstance(ns, dict) or not {'database', 'server', 'data_source', 'tables'} <= set(ns)
                    or set(ns) - {'database', 'server', 'data_source', 'tables', 'table_prefixes'}):
                raise ValueError('Invalid namespace source')
            db = _ident(ns['database'])
            if db.casefold() in seen:
                raise ValueError('Ambiguous physical database registration')
            seen.add(db.casefold())
            if ns['server'] is None:
                if ns['data_source'] is not None or db.casefold() != config['database'].casefold():
                    raise ValueError('Local namespace must match actual service database')
            elif (not isinstance(ns['server'], str) or
                    not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,127}', ns['server']) or
                    not isinstance(ns['data_source'], str) or
                    not re.fullmatch(r'[A-Za-z0-9_.:\-]{1,255}', ns['data_source'])):
                raise ValueError('Existing remote route and endpoint must be explicit')
            if ns['tables'] is not None and (not isinstance(ns['tables'], list) or
                    not ns['tables'] or len(ns['tables']) > 50 or
                    any(not isinstance(t, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}', t) for t in ns['tables']) or
                    len(set(t.casefold() for t in ns['tables'])) != len(ns['tables'])):
                raise ValueError('Explicit finite local/source table allowlist required')
            prefixes = ns.get('table_prefixes')
            if prefixes is not None:
                if (not isinstance(prefixes, list) or not 1 <= len(prefixes) <= 20 or
                        any(not isinstance(v, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}', v) for v in prefixes)
                        or len(set(v.casefold() for v in prefixes)) != len(prefixes)):
                    raise ValueError('Finite literal catalog table prefixes required')
                if ns['tables'] is not None and any(not any(t.casefold().startswith(v.casefold()) for v in prefixes) for t in ns['tables']):
                    raise ValueError('Table allowlist conflicts with namespace prefix scope')
        self.config = json.loads(json.dumps(config))
        self.root = root_transport
        self.data_factory = data_factory or RegisteredNativeReadonlyTransport
        self.data = None
        self.directory = None
        self.inventory = None
        self.names = {}
        self.metadata = {}
        self.bindings = {}
        self.proofs = {}
        self.routes = []
        self.resources = []

    def _start(self):
        if self.root is None:
            self.root = RegisteredNativeReadonlyTransport(
                {k: self.config[k] for k in ['profiles_file', 'profile_id', 'database']},
                catalog=RegisteredNamespaceCatalog([]))
        identity = self.root.preflight()
        address = self.root.fetch("SELECT TOP (1) CONVERT(nvarchar(128), CONNECTIONPROPERTY('local_net_address')) AS local_net_address", 1)
        if (identity.get('connected') is not True or identity.get('database') != self.config['database'] or
                address != [{'local_net_address': self.config['expected_address']}]):
            raise ValueError('Composite service identity changed')
        if self.directory is None:
            self.directory = TemporaryDirectory(prefix='registered-source-catalog-')
        return identity

    def preflight(self):
        identity = self._start()
        return {**identity, 'catalog_kind': self.config['kind'],
                'catalog_databases': [n['database'] for n in self.config['namespaces']],
                'database_modified': False, 'database_credentials_exported': False}

    def _packet(self, sql, limit):
        return self.root._preview(sql, limit)

    def _remote(self, ns):
        outer = self
        class Metadata:
            def preflight(self):
                outer._start()
                if ns['server'] is None:
                    return outer.root.preflight()
                literal = "N'" + ns['server'].replace("'", "''") + "'"
                rows = parse_preview_packet(outer._packet(
                    'SELECT TOP (2) name,data_source FROM sys.servers WHERE name=' + literal, 2), 2)
                if rows != [{'name': ns['server'], 'data_source': ns['data_source']}]:
                    raise ValueError('Pinned existing link changed')
                inner = "SELECT DB_NAME() AS default_database,CONVERT(nvarchar(128),CONNECTIONPROPERTY('local_net_address')) AS endpoint"
                rows = parse_preview_packet(self._preview(inner, 1), 1)
                if len(rows) != 1 or rows[0]['endpoint'] != ns['data_source']:
                    raise ValueError('Remote metadata endpoint changed')
                return {'connected': True, 'database': rows[0]['default_database'],
                        'metadata_database': ns['database'], 'endpoint': rows[0]['endpoint'],
                        'access_path': 'remote fixed metadata SELECT through existing link; not direct ODBC'}
            def _preview(self, sql, limit):
                if ns['server'] is None:
                    return outer._packet(sql, limit)
                actual = ('SELECT TOP (' + str(limit) + ') * FROM OPENQUERY([' + ns['server'] +
                          "] , '" + sql.replace("'", "''") + "')")
                return outer._packet(actual, limit)
        return Metadata()

    def _inventory(self):
        if self.inventory is not None:
            return self.inventory
        self._start()
        records = []
        for number, ns in enumerate(self.config['namespaces']):
            adapter = self._remote(ns)
            adapter.preflight()
            predicate = ''
            if ns.get('table_prefixes'):
                predicate = ' AND (' + ' OR '.join("LEFT(TABLE_NAME," + str(len(p)) + ")=N'" + p + "'"
                                                    for p in ns['table_prefixes']) + ')'
            sql = ('SELECT TOP (5001) TABLE_SCHEMA,TABLE_NAME,TABLE_TYPE FROM [' + ns['database'] +
                   '].INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA=\'dbo\'' + predicate + ' ORDER BY TABLE_NAME')
            rows = parse_preview_packet(adapter._preview(sql, 5001), 5001)
            if len(rows) >= 5001:
                raise ValueError('Complete namespace name inventory exceeds existing budget')
            allowed = None if ns['tables'] is None else {t.casefold() for t in ns['tables']}
            found = set()
            for row in rows:
                if row['TABLE_SCHEMA'] != 'dbo' or row['TABLE_TYPE'] not in {'VIEW', 'BASE TABLE'}:
                    raise ValueError('Unexpected catalog inventory scope')
                physical = row['TABLE_NAME']
                if ns.get('table_prefixes') and not any(physical.casefold().startswith(p.casefold()) for p in ns['table_prefixes']):
                    raise ValueError('Returned table is outside declared namespace prefix scope')
                if allowed is not None and physical.casefold() not in allowed:
                    continue
                found.add(physical.casefold())
                alias = physical
                if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}', alias) or alias.casefold() in self.names:
                    safe = re.sub(r'[^A-Za-z0-9_]', '_', physical)[:90]
                    alias = 'ns' + str(number) + '_' + safe + '_' + hashlib.sha256((ns['database'] + '\0' + physical).encode()).hexdigest()[:12]
                if alias.casefold() in self.names:
                    raise ValueError('Registered catalog alias collision')
                self.names[alias.casefold()] = (ns, physical, alias)
                records.append({**row, 'TABLE_NAME': alias})
            if allowed is not None and found != allowed:
                raise ValueError('Declared namespace tables are absent or invisible')
        if len(records) >= 5001:
            raise ValueError('Combined name inventory exceeds existing budget')
        self.inventory = sorted(records, key=lambda r: (r['TABLE_SCHEMA'], r['TABLE_NAME']))
        return self.inventory

    def _columns(self, alias):
        self._inventory()
        key = alias.casefold()
        if key not in self.names:
            raise ValueError('Metadata alias was not in the frozen inventory')
        if key in self.metadata:
            return self.metadata[key]
        ns, physical, canonical = self.names[key]
        native = probe_registered_columns(self._remote(ns), ns['database'], [physical],
                                           [ns['database']], max_rows=5000, include_storage=True)
        directory = Path(self.directory.name)
        native_path = directory / (hashlib.sha256(key.encode()).hexdigest() + '-native.json')
        native_packet = {'state': 'measured', 'capture': native}
        native_path.write_text(json.dumps(native_packet, ensure_ascii=False, sort_keys=True))
        if ns['server'] is not None:
            linked = probe_linked_columns(self.root, server=ns['server'], database=ns['database'],
                tables=[physical], approved_routes=[{k: ns[k] for k in ['server', 'database', 'data_source']}],
                max_rows=5000, include_storage=True)
            if native['rows'] != linked['rows']:
                raise ValueError('Independent complete metadata paths differ')
            linked_path = directory / (hashlib.sha256(key.encode()).hexdigest() + '-linked.json')
            linked_path.write_text(json.dumps(linked, ensure_ascii=False, sort_keys=True))
            runtime = build_routed_runtime({'registry_resources': []}, native_capture_file=native_path,
                linked_capture_file=linked_path, server=ns['server'], tables=[physical])
            resource = runtime['registry_resources'][0]
            self.routes.extend(runtime['remote_resource_routes'])
            proof = {'native': native_packet, 'linked': linked}
        else:
            resource = {'database': ns['database'], 'schema': 'dbo', 'table': physical,
                        'columns': [{'name': r['COLUMN_NAME'], 'type': r['DATA_TYPE'],
                                     'ordinal_position': r['ORDINAL_POSITION']} for r in native['rows']],
                        'source_sha256': hashlib.sha256(native_path.read_bytes()).hexdigest(),
                        'provenance': 'complete local native metadata; actual default database verified'}
            proof = {'native': native_packet}
        self.resources.append(resource)
        self.bindings[key] = {'alias': canonical, 'server': ns['server'], 'resource': resource}
        self.proofs[key] = proof
        self.metadata[key] = [{'TABLE_SCHEMA': 'dbo', 'TABLE_NAME': canonical,
            **{k: r[k] for k in ['COLUMN_NAME', 'DATA_TYPE', 'ORDINAL_POSITION']}} for r in native['rows']]
        if self.data is not None:
            self.data.close(); self.data = None
        return self.metadata[key]

    def fetch(self, sql, limit):
        if type(limit) is not int or not 1 <= limit <= 5001:
            raise ValueError('Finite preview budget required')
        statements = [s for s in sqlglot.parse(sql, read='tsql') if s is not None]
        if len(statements) != 1 or not isinstance(statements[0], exp.Select):
            raise ValueError('Exactly one source-only SELECT required')
        tree = statements[0]
        canonical = tree.sql(dialect='tsql', comments=False, normalize=True)
        inv = 'SELECT TOP (' + str(limit) + ') TABLE_SCHEMA,TABLE_NAME,TABLE_TYPE FROM INFORMATION_SCHEMA.TABLES ORDER BY TABLE_SCHEMA,TABLE_NAME'
        if canonical == sqlglot.parse_one(inv, read='tsql').sql(dialect='tsql', normalize=True):
            return self._inventory()[:limit]
        if isinstance(tree, exp.Select) and tree.find(exp.Where) is not None:
            names = [v.this for v in tree.walk() if isinstance(v, exp.National) or
                     isinstance(v, exp.Literal) and v.is_string]
            if len(names) == 2 and names[0] == 'dbo':
                expected = ("SELECT TOP (" + str(limit) + ") TABLE_SCHEMA,TABLE_NAME,COLUMN_NAME,DATA_TYPE,ORDINAL_POSITION "
                            "FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=N'dbo' AND TABLE_NAME=N'" +
                            names[1].replace("'", "''") + "' ORDER BY ORDINAL_POSITION")
                if canonical == sqlglot.parse_one(expected, read='tsql').sql(dialect='tsql', normalize=True):
                    return self._columns(names[1])[:limit]
        refs = []
        for row in self.bindings.values():
            base = 'dbo.' + row['alias']
            refs.append('schema:u9:table:' + base)
            refs.extend('schema:u9:column:' + base + '.' + c['name'] for c in row['resource']['columns'])
        bound = bind_physical_namespaces(sql, list(self.bindings.values()), refs, limit,
                                         include_servers=False)
        if self.data is None:
            self.data = self.data_factory({k: self.config[k] for k in ['profiles_file', 'profile_id', 'database']},
                catalog=RegisteredNamespaceCatalog(self.resources), remote_routes=self.routes)
        return _json_preview(self.data.fetch(bound, limit))

    def export_namespace_bindings(self, index):
        from report_agent.evidence.index import NormalizedEvidenceIndex
        aliases = [r.ref_id.removeprefix('schema:u9:table:dbo.') for r in index.records
                   if r.ref_id.startswith('schema:u9:table:dbo.')]
        if any(a.casefold() not in self.bindings for a in aliases):
            raise ValueError('Every indexed alias needs complete physical metadata')
        config = {**index.config, 'physical_namespace_bindings': [self.bindings[a.casefold()] for a in aliases],
                  'physical_namespace_proofs': {a: self.proofs[a.casefold()] for a in aliases},
                  'physical_namespace_inventory': [
                      {'alias': alias, 'database': ns['database'], 'server': ns['server'],
                       'data_source': ns['data_source'], 'table': physical,
                       'table_type': next(r['TABLE_TYPE'] for r in self.inventory if r['TABLE_NAME'] == alias)}
                      for ns, physical, alias in self.names.values()],
                  'catalog_namespace_scope': 'Registered aliases over approved sources; not server-local dbo objects.'}
        return NormalizedEvidenceIndex(index.version, index.records, index.source_hashes, config)

    def restore_namespace_inventory(self, index):
        """Resume against the original alias-to-source map, not today's collisions."""
        rows = index.config.get('physical_namespace_inventory')
        if not isinstance(rows, list) or not rows or len(rows) >= 5001 or self.inventory is not None:
            raise ValueError('Frozen namespace inventory required before discovery')
        names = {}; inventory = []; physicals = set()
        for row in rows:
            if not isinstance(row, dict) or set(row) != {'alias', 'database', 'server', 'data_source', 'table', 'table_type'}:
                raise ValueError('Invalid frozen namespace identity')
            _ident(row['alias'])
            if (not isinstance(row['table'], str) or not row['table'] or '\0' in row['table'] or
                    row['table_type'] not in {'VIEW', 'BASE TABLE'}):
                raise ValueError('Invalid frozen physical object')
            key = row['alias'].casefold()
            matches = [ns for ns in self.config['namespaces'] if all(ns[k] == row[k]
                       for k in ['database', 'server', 'data_source'])]
            if len(matches) != 1 or key in names:
                raise ValueError('Frozen namespace no longer belongs to approved sources')
            ns = matches[0]
            if ns['tables'] is not None and row['table'].casefold() not in {t.casefold() for t in ns['tables']}:
                raise ValueError('Frozen source table exceeds its allowlist')
            if ns.get('table_prefixes') and not any(row['table'].casefold().startswith(p.casefold()) for p in ns['table_prefixes']):
                raise ValueError('Frozen source table exceeds namespace prefix scope')
            physical = (row['database'].casefold(), row['table'].casefold())
            if physical in physicals:
                raise ValueError('Duplicate frozen physical object')
            physicals.add(physical)
            names[key] = (ns, row['table'], row['alias'])
            inventory.append({'TABLE_SCHEMA': 'dbo', 'TABLE_NAME': row['alias'], 'TABLE_TYPE': row['table_type']})
        self.names = names
        self.inventory = inventory

    def close(self):
        if self.data is not None:
            self.data.close(); self.data = None
        if self.root is not None:
            self.root.close(); self.root = None
        if self.directory is not None:
            self.directory.cleanup(); self.directory = None
