"""Closed evaluator-side module-definition metadata; never execute definitions."""
import hashlib
import re
from .preview_protocol import parse_preview_packet
from .registered_catalog import _metadata_integer


def discover_module_names(transport, *, database, schema, contains_identifier,
                          max_matches=20, approved_databases=None):
    """Discover finite view/function names mentioning one approved identifier.

    This bootstrap reads fixed catalog columns only. It never returns executable
    definitions, reads business rows, or authorizes procedure execution. Reading
    a selected definition remains a separate explicit bounded operation.
    """
    identifier=r'[A-Za-z_][A-Za-z0-9_]{0,127}'
    if any(not isinstance(v,str) or not re.fullmatch(identifier,v)
           for v in (database,schema,contains_identifier)):
        raise ValueError('Explicit metadata identifiers required')
    if type(max_matches) is not int or not 1<=max_matches<=20:
        raise ValueError('One to twenty module matches required')
    if approved_databases is not None:
        if (not isinstance(approved_databases,(list,tuple)) or not approved_databases or
                any(not isinstance(v,str) or not re.fullmatch(identifier,v) for v in approved_databases) or
                database not in approved_databases):
            raise ValueError('Explicit metadata database approval required')
    identity=transport.preflight()
    if (not isinstance(identity,dict) or identity.get('connected') is not True or
            not isinstance(identity.get('database'),str) or not identity['database'] or
            (identity['database']!=database and approved_databases is None)):
        raise ValueError('Module metadata database identity mismatch')
    sql=(f"SELECT TOP ({max_matches}) o.name AS name,RTRIM(o.type) AS object_type "
         f"FROM [{database}].sys.objects o JOIN [{database}].sys.schemas s ON s.schema_id=o.schema_id "
         f"JOIN [{database}].sys.sql_modules m ON m.object_id=o.object_id "
         f"WHERE s.name=N'{schema}' AND o.type IN ('V','FN','IF','TF') "
         f"AND CHARINDEX(N'{contains_identifier}',m.definition)>0 ORDER BY o.name")
    packet=transport._preview(sql,max_matches);rows=parse_preview_packet(packet,max_matches)
    if [c['columnName'] for c in packet['data']['columns']]!=['name','object_type']:
        raise ValueError('Unexpected module discovery shape')
    if (len({r['name'] for r in rows})!=len(rows) or any(
            not isinstance(r['name'],str) or not re.fullmatch(identifier,r['name']) or
            r['object_type'] not in {'V','FN','IF','TF'} for r in rows)):
        raise ValueError('Unexpected module discovery identity')
    return {'state':'measured','identity':identity,'database':database,'schema':schema,
        'contains_identifier':contains_identifier,'modules':rows,
        'selected_scope_complete':len(rows)<max_matches,'max_matches':max_matches,
        'query_sha256':hashlib.sha256(sql.encode()).hexdigest(),
        'definition_executed':False,'database_modified':False,
        'verification_scope':'visible catalog names only; not business rules or missing-module proof'}


def probe_module_definition(transport,*,database,schema,name,max_bytes=256*1024,
                            approved_databases=None):
    for value in (database,schema,name):
        if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}',value):
            raise ValueError('Invalid explicit module identifier')
    if type(max_bytes) is not int or not 2<=max_bytes<=1024*1024:
        raise ValueError('Finite module definition byte budget required')
    # An administrator can explicitly authorize fixed metadata in another
    # database on the same verified transport. Keep its real default identity;
    # never relabel a master/supplier connection as a direct U9 connection.
    if approved_databases is not None:
        if (not isinstance(approved_databases, (list, tuple)) or
                not approved_databases or any(not isinstance(v, str) or
                not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}', v)
                for v in approved_databases) or database not in approved_databases):
            raise ValueError('Explicit module metadata database approval required')
    identity=transport.preflight()
    if (not isinstance(identity,dict) or identity.get('connected') is not True or
            not isinstance(identity.get('database'), str) or not identity['database'] or
            (identity['database']!=database and approved_databases is None)):
        raise ValueError('Module metadata database identity mismatch')
    # Only these fixed local catalog resources and validated identifier literals
    # are queried. This bootstrap does not expand the business-query allowlist.
    sql=("SELECT TOP (2) o.name AS name, RTRIM(o.type) AS object_type, "
         "CASE WHEN m.definition IS NULL THEN N'0' "
         f"WHEN DATALENGTH(m.definition)>{max_bytes} THEN N'2' "
         "ELSE N'1'+m.definition END AS definition, "
         "COALESCE(DATALENGTH(m.definition),-1) AS definition_bytes "
         f"FROM [{database}].sys.objects AS o JOIN [{database}].sys.schemas AS s ON o.schema_id=s.schema_id "
         f"LEFT JOIN [{database}].sys.sql_modules AS m ON o.object_id=m.object_id "
         f"WHERE s.name=N'{schema}' AND o.name=N'{name}' AND o.type IN ('FN','IF','TF','P','V')")
    packet=transport._preview(sql,2);rows=parse_preview_packet(packet,2)
    fields=['name','object_type','definition','definition_bytes']
    if [c['columnName'] for c in packet['data']['columns']]!=fields or len(rows)>1:
        raise ValueError('Unexpected module metadata shape')
    receipt={'state':'unavailable','identity':identity,'database':database,'schema':schema,'name':name,
        'query_sha256':hashlib.sha256(sql.encode()).hexdigest(),'definition_executed':False,
        'database_modified':False,'verification_scope':'definition visibility only; not semantics or dependency completeness'}
    if not rows:return {**receipt,'reason':'object_absent_or_not_visible'}
    row=rows[0]
    if row['name']!=name or row['object_type'] not in {'FN','IF','TF','P','V'}:
        raise ValueError('Module metadata identity mismatch')
    encoded_size=row['definition_bytes']
    size=-1 if encoded_size=='-1' or type(encoded_size) is int and encoded_size==-1 else _metadata_integer(encoded_size,minimum=0,maximum=2147483647)
    value=row['definition']
    if size==-1 and value=='0':return {**receipt,'reason':'definition_not_visible','object_type':row['object_type']}
    if size>max_bytes and value=='2':return {**receipt,'reason':'definition_byte_budget_exceeded'}
    if not isinstance(value,str) or not value.startswith('1') or size<0:
        raise ValueError('Invalid module definition encoding')
    definition=value[1:];raw=definition.encode('utf-16-le')
    if len(raw)!=size or size>max_bytes:raise ValueError('Module definition length mismatch')
    return {**receipt,'state':'measured','object_type':row['object_type'],'definition':definition,
            'definition_bytes':size,'definition_sha256':hashlib.sha256(raw).hexdigest()}
