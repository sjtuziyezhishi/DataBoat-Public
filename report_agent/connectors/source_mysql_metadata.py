"""Closed MySQL-compatible original-source metadata, separate from T-SQL gates.

There is no caller-provided SQL argument. The original CPT connection binding
must be independently pinned by the file-driven source-capture job.
"""
import hashlib,re
from datetime import datetime,timezone
import sqlglot
from sqlglot import exp
from .preview_protocol import parse_preview_packet
from .registered_catalog import _metadata_integer

MYSQL_NAMESPACE_SQL='SELECT DATABASE() AS current_database, @@hostname AS server_hostname, @@port AS server_port, VERSION() AS product_version LIMIT 1'
_FIELDS=['current_database','server_hostname','server_port','product_version']


def probe_mysql_source_namespace(transport,*,connection_name):
    """One fixed scalar metadata SELECT, zero business rows and no mutation.

    Generic FineReportReadonlyTransport.fetch intentionally remains T-SQL-only.
    This narrow adapter validates its compiler-owned MySQL AST then uses the
    existing authenticated preview protocol. It does not authorize other SQL.
    """
    if not isinstance(connection_name,str) or not re.fullmatch(r'[A-Za-z0-9_\-]{1,80}',connection_name) or transport.config.get('connection_name')!=connection_name:
        raise ValueError('Exact original normalized source connection required')
    trees=sqlglot.parse(MYSQL_NAMESPACE_SQL,read='mysql')
    if len(trees)!=1 or not isinstance(trees[0],exp.Select):raise ValueError('Exactly one closed MySQL namespace SELECT required')
    tree=trees[0]
    expected=[('current_database','SCHEMA()'),('server_hostname','@@hostname'),('server_port','@@port'),('product_version','VERSION()')]
    if (not isinstance(tree,exp.Select) or {k for k,v in tree.args.items() if v is not None}!={'expressions','limit'}
        or tree.args['limit'].expression.sql()!='1' or list(tree.find_all(exp.Table))
        or [(p.alias,p.this.sql(dialect='mysql')) for p in tree.expressions]!=expected):
        raise ValueError('Closed MySQL namespace metadata compiler mismatch')
    before=datetime.now(timezone.utc).isoformat();packet=transport._preview(MYSQL_NAMESPACE_SQL,1);after=datetime.now(timezone.utc).isoformat()
    rows=parse_preview_packet(packet,1)
    if [c['columnName'] for c in packet['data']['columns']]!=_FIELDS or len(rows)!=1:raise ValueError('Unexpected MySQL namespace metadata shape')
    row=rows[0]
    if (not isinstance(row['current_database'],str) or not row['current_database'] or len(row['current_database'])>128 or any(c in row['current_database'] for c in '\0\r\n')
        or not isinstance(row['server_hostname'],str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,255}',row['server_hostname'])
        or not isinstance(row['product_version'],str) or not re.fullmatch(r'[0-9]+\.[0-9]+(?:\.[0-9]+)?[A-Za-z0-9_.+~-]{0,100}',row['product_version'])):
        raise ValueError('Unestablished MySQL source namespace')
    port=_metadata_integer(row['server_port'],minimum=1,maximum=65535)
    return {'state':'source_namespace_measured','provider':'mysql_compatible','database':row['current_database'],'hostname':row['server_hostname'],
        'port':port,'product_version':row['product_version'],'connection_name':connection_name,
        'query_sha256':hashlib.sha256(MYSQL_NAMESPACE_SQL.encode()).hexdigest(),'observed_before_utc':before,'observed_after_utc':after,
        'business_rows_read':0,'database_modified':False,'historical_finereport_session_equivalence_verified':False}
