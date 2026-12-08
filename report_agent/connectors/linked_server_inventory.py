"""Fixed read-only routing metadata; registrations do not authorize remote reads."""
from datetime import datetime, timezone
import hashlib

import sqlglot
from sqlglot import exp

from report_agent.execution.shared_validation import validate_evidenced_read_only_sql
from .preview_protocol import parse_preview_packet
from .registered_catalog import _metadata_integer


_FIELDS = ('server_id', 'name', 'data_source', 'catalog')


def probe_linked_server_inventory(transport, *, max_rows=50):
    """No caller-supplied SQL, provider strings, secrets, DDL or remote execution.

    Like the column bootstrap, validate an equivalent closed metadata schema
    copy before issuing this one fixed sys.servers query through normal preview.
    The ordinary data SELECT gate is unchanged.
    """
    if type(max_rows) is not int or not 1 <= max_rows <= 50:
        raise ValueError('Linked server metadata budget must be between 1 and 50')
    sql = (f'SELECT TOP ({max_rows+1}) server_id, name, '
           "CASE WHEN data_source IS NULL THEN N'0' ELSE N'1'+CONVERT(nvarchar(max),data_source) END AS data_source, "
           "CASE WHEN catalog IS NULL THEN N'0' ELSE N'1'+CONVERT(nvarchar(128),catalog) END AS catalog "
           'FROM sys.servers ORDER BY server_id')
    tree = sqlglot.parse_one(sql, read='tsql')
    sources = list(tree.find_all(exp.Table))
    if len(sources) != 1 or (sources[0].catalog, sources[0].db, sources[0].name) != ('', 'sys', 'servers'):
        raise ValueError('Invalid fixed routing metadata resource')
    sources[0].set('db', exp.to_identifier('dbo'))
    refs = ['schema:u9:table:dbo.servers'] + ['schema:u9:column:dbo.servers.'+f for f in _FIELDS]
    validate_evidenced_read_only_sql(tree.sql(dialect='tsql'), max_rows+1, 'tsql', refs)
    identity = transport.preflight()
    if not isinstance(identity, dict) or identity.get('connected') is not True:
        raise ValueError('Routing metadata requires successful transport preflight')
    packet = transport._preview(sql, max_rows+1)
    rows = parse_preview_packet(packet, max_rows+1)
    if [c['columnName'] for c in packet['data']['columns']] != list(_FIELDS):
        raise ValueError('Unexpected routing metadata columns')
    if len(rows) > max_rows:
        raise ValueError('Routing metadata sentinel reached; capture incomplete')
    ids = set()
    for row in rows:
        row['server_id'] = _metadata_integer(row['server_id'], minimum=0, maximum=2147483647)
        if row['server_id'] in ids or not isinstance(row['name'], str) or not row['name']:
            raise ValueError('Invalid or duplicate routing metadata identity')
        ids.add(row['server_id'])
        for field in ('data_source', 'catalog'):
            value = row[field]
            if not isinstance(value, str) or not (value == '0' or value.startswith('1')):
                raise ValueError('Uncertified routing metadata NULL')
            row[field] = None if value == '0' else value[1:]
    return {'state':'measured','origin':'fixed-readonly-metadata','complete':True,
            'identity':identity,'rows':rows,'query_sha256':hashlib.sha256(sql.encode()).hexdigest(),
            'collected_at':datetime.now(timezone.utc).isoformat(),
            'verification_scope':'Linked-server registrations only; not remote identity, accessibility or business semantics',
            'target_access_verified':False,'database_modified':False}
