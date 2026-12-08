"""Read evaluator snapshots from an original, captured linked namespace.

Unlike VerifiedRemoteRoutes this does not substitute a local/direct table with a
linked table. The caller supplies the original four-part SELECT, which is sent
unchanged after a full logical gate and fresh exact linked inventory check.
No company EXEC, writes, parameters, credentials or model calls are accepted.
"""
import hashlib

import sqlglot
from sqlglot import exp

from report_agent.connectors.linked_server_inventory import probe_linked_server_inventory
from report_agent.connectors.preview_protocol import parse_preview_packet
from report_agent.connectors.verified_remote_routes import _capture
from report_agent.execution.registered_namespaces import (
    RegisteredNamespaceCatalog, validate_registered_read_only_sql,
)


class OriginalLinkedSnapshotSource:
    def __init__(self, transport, *, capture_file, capture_sha256, server, database):
        capture = _capture(capture_file, capture_sha256, False)
        if (capture.get('server') != server or capture.get('database') != database
                or capture.get('schema') != 'dbo'
                or capture.get('route', {}).get('name') != server
                or not capture.get('route', {}).get('data_source')):
            raise ValueError('Original linked namespace does not match captured identity')
        rows = capture['rows']
        tables = capture['tables']
        if not isinstance(tables, list) or not tables or len(set(tables)) != len(tables):
            raise ValueError('Explicit complete linked table capture required')
        resources = []
        for table in tables:
            columns = [r for r in rows if r['TABLE_NAME'] == table]
            if not columns or [r['ORDINAL_POSITION'] for r in columns] != list(range(1, len(columns) + 1)):
                raise ValueError('Complete ordinal linked column closure required')
            resources.append({'database': database, 'schema': 'dbo', 'table': table,
                              'columns': [{'name': r['COLUMN_NAME'], 'type': r['DATA_TYPE']} for r in columns],
                              'source_sha256': capture_sha256, 'provenance': 'original linked metadata capture'})
        if any(r['TABLE_NAME'] not in tables for r in rows):
            raise ValueError('Undeclared linked capture rows')
        self.catalog = RegisteredNamespaceCatalog(resources)
        self.transport = transport
        self.server, self.database = server, database
        self.endpoint = capture['route']['data_source']
        self.capture_sha256 = capture_sha256
        self.capture_identity = capture['identity']

    def fetch(self, sql, limit):
        if type(limit) is not int or not 1 <= limit <= 5000:
            raise ValueError('Finite original linked snapshot budget required')
        trees = sqlglot.parse(sql, read='tsql')
        if len(trees) != 1 or not isinstance(trees[0], exp.Select):
            raise ValueError('Exactly one explicit original linked SELECT required')
        logical = trees[0].copy()
        count = 0
        for table in logical.find_all(exp.Table):
            target = table.this
            if (table.catalog != self.server or table.db != self.database
                    or not isinstance(target, exp.Dot)
                    or not isinstance(target.this, exp.Identifier)
                    or not isinstance(target.expression, exp.Identifier)
                    or target.this.name != 'dbo'):
                raise ValueError('Only the exact original captured linked namespace is permitted')
            table.set('catalog', exp.to_identifier(self.database))
            table.set('db', exp.to_identifier('dbo'))
            table.set('this', target.expression.copy())
            count += 1
        if not count:
            raise ValueError('An original linked physical input is required')
        validate_registered_read_only_sql(logical.sql(dialect='tsql'), limit, self.catalog,
                                          default_database=self.database)
        identity = self.transport.preflight()
        for key in ('database', 'profile_id', 'identity_mode'):
            if not self.capture_identity.get(key) or identity.get(key) != self.capture_identity[key]:
                raise ValueError('Original linked source connection identity changed')
        inventory = probe_linked_server_inventory(self.transport)
        matches = [r for r in inventory['rows'] if r['name'] == self.server and r['server_id'] > 0]
        if len(matches) != 1 or matches[0]['data_source'] != self.endpoint:
            raise ValueError('Original linked endpoint changed')
        # Only the validated caller text is executed. Logical SQL is never sent.
        packet = self.transport._preview(sql, limit)
        rows = parse_preview_packet(packet, limit)
        self.last_receipt = {'original_sql_sha256': hashlib.sha256(sql.encode()).hexdigest(),
                             'capture_sha256': self.capture_sha256,
                             'inventory_query_sha256': inventory['query_sha256'],
                             'server': self.server, 'database': self.database,
                             'endpoint': self.endpoint, 'rows_returned': len(rows),
                             'sql_rewritten': False, 'database_modified': False,
                             'business_correctness_verified': False}
        return rows
