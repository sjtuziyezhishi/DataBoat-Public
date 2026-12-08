"""Fixed metadata-only bootstrap, separate from registered data SELECT execution."""
from datetime import datetime, timezone
import hashlib
import json
import re

import sqlglot
from sqlglot import exp
from report_agent.execution.safety import validate_read_only_preamble
from report_agent.execution.shared_validation import validate_evidenced_read_only_sql
from .finereport_readonly import EvidenceTransportUnavailable


_FIELDS = ('TABLE_NAME', 'COLUMN_NAME', 'DATA_TYPE', 'NUMERIC_PRECISION',
           'NUMERIC_SCALE', 'ORDINAL_POSITION', 'IS_NULLABLE')
_NULL_TOKEN='__METADATA_NULL__'


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}', value):
        raise ValueError('metadata identifiers must be simple exact identifiers')
    return value


def _metadata_integer(value, *, minimum, maximum, nullable=False):
    """Normalize the exact integer text returned by FineReport metadata preview."""
    if value is None and nullable:
        return None
    if isinstance(value,str):
        # Reject whitespace, signs, leading zeroes, exponent/decimal notation
        # and oversized strings before converting; never round a number.
        if len(value)>10 or not re.fullmatch(r'(?:0|[1-9][0-9]*)',value):
            raise ValueError('invalid metadata integer encoding')
        value=int(value)
    if type(value) is not int or not minimum<=value<=maximum:
        raise ValueError('metadata integer outside allowed range')
    return value


def probe_registered_columns(transport, database, tables, approved_databases, max_rows=5000, *, include_storage=False):
    """Capture complete requested dbo column schemas with a sentinel row budget.

    Inputs and allowlist are administrator configuration, never model output.
    No SQL argument or arbitrary metadata source is accepted. Endpoint pinning
    and permission to inspect each namespace remain caller responsibilities.
    """
    if type(include_storage) is not bool:raise ValueError('Explicit storage metadata flag required')
    fields=(*_FIELDS,'CHARACTER_MAXIMUM_LENGTH','DATETIME_PRECISION','COLLATION_NAME') if include_storage else _FIELDS
    database = _identifier(database)
    if isinstance(approved_databases, (str, bytes)):
        raise ValueError('explicit administrator database allowlist required')
    allowed = tuple(_identifier(db) for db in approved_databases)
    if database not in allowed:
        raise ValueError('database is not explicitly approved')
    if isinstance(tables, (str, bytes)):
        raise ValueError('explicit table list required')
    tables = tuple(_identifier(table) for table in tables)
    if not 1 <= len(tables) <= 50 or len({t.casefold() for t in tables}) != len(tables):
        raise ValueError('one to fifty distinct tables required')
    if type(max_rows) is not int or not 1 <= max_rows <= 5000:
        raise ValueError('metadata row budget must be between one and 5000')
    literals = ', '.join("N'" + table.replace("'", "''") + "'" for table in tables)
    projections=[("COALESCE(CAST("+field+" AS varchar(3)), '"+_NULL_TOKEN+"') AS "+field)
                 if field in {'NUMERIC_PRECISION','NUMERIC_SCALE'} else field for field in _FIELDS]
    if include_storage:
        projections.extend(["COALESCE(CONVERT(varchar(12),CHARACTER_MAXIMUM_LENGTH), '"+_NULL_TOKEN+"') AS CHARACTER_MAXIMUM_LENGTH",
            "COALESCE(CONVERT(varchar(3),DATETIME_PRECISION), '"+_NULL_TOKEN+"') AS DATETIME_PRECISION",
            "CASE WHEN COLLATION_NAME IS NULL THEN N'0' ELSE N'1'+COLLATION_NAME END AS COLLATION_NAME"])
    sql = (f'SELECT TOP ({max_rows + 1}) ' + ', '.join(projections)
           + f' FROM [{database}].INFORMATION_SCHEMA.COLUMNS'
           + " WHERE TABLE_SCHEMA=N'dbo' AND TABLE_NAME IN (" + literals + ')'
           + ' ORDER BY TABLE_NAME, ORDINAL_POSITION')
    validate_read_only_preamble(sql)
    trees = sqlglot.parse(sql, read='tsql')
    if len(trees) != 1 or not isinstance(trees[0], exp.Select):
        raise ValueError('invalid fixed metadata SELECT')
    sources = list(trees[0].find_all(exp.Table))
    if len(sources) != 1 or (sources[0].catalog, sources[0].db, sources[0].name) != (database, 'INFORMATION_SCHEMA', 'COLUMNS'):
        raise ValueError('invalid fixed metadata resource')
    # Validate a copy with the shared read-only AST/column/finite-TOP gate.
    source = sources[0]
    source.set('catalog', None)
    source.set('db', exp.to_identifier('dbo'))
    refs = ['schema:u9:table:dbo.COLUMNS'] + [
        'schema:u9:column:dbo.COLUMNS.' + field for field in (*fields, 'TABLE_SCHEMA')]
    validate_evidenced_read_only_sql(trees[0].sql(dialect='tsql'), max_rows + 1, 'tsql', refs)
    identity = transport.preflight()
    if not isinstance(identity, dict) or identity.get('connected') is not True:
        raise ValueError('metadata capture requires successful transport preflight')
    packet = transport._preview(sql, max_rows + 1)
    if isinstance(packet, dict) and packet.get('errorCode') in {'client_timeout', 'transport_failure'}:
        raise EvidenceTransportUnavailable('Metadata preview transport deadline/failure')
    if not isinstance(packet, dict) or packet.get('errorCode'):
        from .preview_protocol import parse_preview_packet
        parse_preview_packet(packet,max_rows+1)
    data = packet.get('data')
    if not isinstance(data, dict) or not isinstance(data.get('columns'), list) or not isinstance(data.get('rows'), list):
        raise ValueError('invalid metadata packet')
    columns = data['columns']
    if any(not isinstance(c, dict) for c in columns) or [c.get('columnName') for c in columns] != list(fields):
        raise ValueError('unexpected metadata response columns')
    if len(data['rows']) > max_rows:
        raise ValueError('metadata sentinel reached; capture is incomplete')
    rows = []
    seen = set()
    requested = {t.casefold() for t in tables}
    present = set()
    for values in data['rows']:
        if not isinstance(values, list) or len(values) != len(fields):
            raise ValueError('invalid metadata row shape')
        row = dict(zip(fields, values))
        if any(not isinstance(row[k], str) or not row[k] for k in ('TABLE_NAME', 'COLUMN_NAME', 'DATA_TYPE')):
            raise ValueError('invalid metadata identifiers/types')
        if row['TABLE_NAME'].casefold() not in requested or row['IS_NULLABLE'] not in {'YES', 'NO'}:
            raise ValueError('metadata scope/nullable mismatch')
        row['ORDINAL_POSITION']=_metadata_integer(row['ORDINAL_POSITION'],minimum=1,maximum=2147483647)
        for key in ('NUMERIC_PRECISION','NUMERIC_SCALE'):
            if row[key]==_NULL_TOKEN:row[key]=None
            row[key]=_metadata_integer(row[key],minimum=0,maximum=255,nullable=True)
        if include_storage:
            size=row['CHARACTER_MAXIMUM_LENGTH']
            row['CHARACTER_MAXIMUM_LENGTH']=(-1 if size=='-1' or type(size) is int and size==-1 else
                _metadata_integer(None if size==_NULL_TOKEN else size,minimum=1,maximum=2147483647,nullable=True))
            value=row['DATETIME_PRECISION']
            row['DATETIME_PRECISION']=_metadata_integer(None if value==_NULL_TOKEN else value,minimum=0,maximum=7,nullable=True)
            collation=row['COLLATION_NAME']
            if collation=='0':row['COLLATION_NAME']=None
            elif isinstance(collation,str) and collation.startswith('1') and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,127}',collation[1:]):
                row['COLLATION_NAME']=collation[1:]
            else:raise ValueError('Invalid storage collation metadata')
        key = (row['TABLE_NAME'].casefold(), row['COLUMN_NAME'].casefold())
        if key in seen:
            raise ValueError('duplicate metadata column')
        seen.add(key)
        present.add(key[0])
        rows.append(row)
    if present != requested:
        raise ValueError('requested table missing or not visible; capture is incomplete')
    for table in requested:
        ordinals = sorted(r['ORDINAL_POSITION'] for r in rows if r['TABLE_NAME'].casefold() == table)
        if len(ordinals) != len(set(ordinals)):
            raise ValueError('duplicate column ordinal')
    rows.sort(key=lambda row: (row['TABLE_NAME'].casefold(), row['ORDINAL_POSITION']))
    receipt = {'rows': rows, 'sql': sql, 'query_sha256': hashlib.sha256(sql.encode()).hexdigest(),
               'collected_at': datetime.now(timezone.utc).isoformat(), 'complete': True,
               'database': database, 'schema': 'dbo', 'tables': list(tables),
               'max_rows': max_rows, 'identity': identity, 'database_modified': False}
    receipt['capture_sha256'] = hashlib.sha256(json.dumps(receipt, sort_keys=True, ensure_ascii=False,
                                                         separators=(',', ':')).encode()).hexdigest()
    return receipt
