"""Closed exact-name source namespace observation through an approved link."""
import hashlib,re
import sqlglot
from sqlglot import exp
from .registered_catalog import _identifier
from .linked_server_inventory import probe_linked_server_inventory
from .preview_protocol import parse_preview_packet
from report_agent.execution.shared_validation import validate_evidenced_read_only_sql


def probe_linked_source_schema(transport,*,server,database,table,approved_routes):
    if not isinstance(server,str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,127}',server):raise ValueError('Exact linked source server required')
    database=_identifier(database);table=_identifier(table)
    if not isinstance(approved_routes,list):raise ValueError('Approved original source route required')
    matches=[r for r in approved_routes if isinstance(r,dict) and r.get('server')==server and r.get('database')==database]
    if len(matches)!=1 or not isinstance(matches[0].get('data_source'),str) or not matches[0]['data_source']:raise ValueError('Approved original source route required')
    inventory=probe_linked_server_inventory(transport)
    routes=[r for r in inventory['rows'] if r['name']==server and r['server_id']>0]
    if len(routes)!=1 or routes[0]['data_source']!=matches[0]['data_source']:raise ValueError('Original source linked address mismatch')
    # TOP2 is sufficient to reject ambiguity, not to claim all namespaces when
    # more than one visible exact-name match exists. No business table is read.
    sql=(f'SELECT TOP (2) TABLE_SCHEMA, TABLE_NAME, TABLE_TYPE FROM [{server}].[{database}].INFORMATION_SCHEMA.TABLES '
         +"WHERE TABLE_NAME=N'"+table+"' ORDER BY TABLE_SCHEMA")
    tree=sqlglot.parse_one(sql,read='tsql');tables=list(tree.find_all(exp.Table))
    if len(tables)!=1:raise ValueError('Closed source namespace metadata compiler mismatch')
    target=tables[0]
    # Only the fixed metadata query is validated with an equivalent local
    # resource; its executed four-part SQL and route proof are retained.
    target.set('catalog',None);target.set('db',exp.to_identifier('dbo'));target.set('this',exp.to_identifier('TABLES'))
    # sqlglot represents four-part names as a Dot under .this.
    refs=['schema:u9:table:dbo.TABLES']+['schema:u9:column:dbo.TABLES.'+k for k in ['TABLE_SCHEMA','TABLE_NAME','TABLE_TYPE']]
    validate_evidenced_read_only_sql(tree.sql(dialect='tsql'),2,'tsql',refs)
    packet=transport._preview(sql,2);rows=parse_preview_packet(packet,2)
    if ([c['columnName'] for c in packet['data']['columns']]!=['TABLE_SCHEMA','TABLE_NAME','TABLE_TYPE']
        or len(rows)!=1 or rows[0]['TABLE_NAME']!=table or rows[0]['TABLE_SCHEMA']!='dbo' or rows[0]['TABLE_TYPE'] not in ['VIEW','BASE TABLE']):
        raise ValueError('Original unqualified source namespace unresolved or ambiguous')
    return {'state':'measured_unique_visible_exact_source_namespace','resolved_schema':'dbo','table':table,
        'qualified_target':{'server':server,'database':database,'schema':'dbo','table':table},
        'local_transport_identity':inventory['identity'],'route':routes[0],
        'rows':rows,'query_sha256':hashlib.sha256(sql.encode()).hexdigest(),'route_inventory_query_sha256':inventory['query_sha256'],
        'business_rows_read':0,'database_modified':False,'historical_finereport_session_equivalence_verified':False,
        'scope':'Unique visible exact-name namespace under measured restricted linked identity; not historical session equivalence or business values.'}
