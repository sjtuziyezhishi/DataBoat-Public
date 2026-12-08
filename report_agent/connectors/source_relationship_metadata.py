"""Bounded source-catalog relationships; never execute a stored procedure."""
import hashlib
import re

from .preview_protocol import parse_preview_packet
from .registered_catalog import _metadata_integer


def _identifier(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}',value):
        raise ValueError('Explicit metadata identifier required')
    return value


def _catalog_name(value):
    # Returned names are data, never substituted back into a query. SQL Server
    # permits Unicode identifiers; keep them without widening input templates.
    if not isinstance(value,str) or not 1<=len(value)<=128 or any(ord(c)<32 for c in value):
        raise ValueError('Invalid returned catalog name')
    return value


def _identity(transport,database,approved):
    if approved is not None and (not isinstance(approved,(list,tuple)) or not approved or
            any(not isinstance(v,str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}',v) for v in approved)
            or database not in approved):
        raise ValueError('Explicit metadata database approval required')
    identity=transport.preflight()
    if (not isinstance(identity,dict) or identity.get('connected') is not True or
            not isinstance(identity.get('database'),str) or not identity['database'] or
            (identity['database']!=database and approved is None)):
        raise ValueError('Metadata database identity mismatch')
    return identity


def discover_procedure_names(transport,*,database,schema,contains_identifier,max_matches=20,approved_databases=None):
    """Return only visible SQL procedure names mentioning a fixed identifier.

    A match need not be a writer. Absence is limited to visible SQL definitions;
    external schedulers, encrypted modules and dynamic references are unknown.
    """
    database,schema,contains_identifier=map(_identifier,(database,schema,contains_identifier))
    if type(max_matches) is not int or not 1<=max_matches<=20:
        raise ValueError('One to twenty procedure matches required')
    identity=_identity(transport,database,approved_databases)
    sql=(f"SELECT TOP ({max_matches}) o.name AS name,RTRIM(o.type) AS object_type "
        f"FROM [{database}].sys.objects o JOIN [{database}].sys.schemas s ON s.schema_id=o.schema_id "
        f"JOIN [{database}].sys.sql_modules m ON m.object_id=o.object_id "
        f"WHERE s.name=N'{schema}' AND o.type='P' "
        f"AND CHARINDEX(N'{contains_identifier}',m.definition)>0 ORDER BY o.name")
    packet=transport._preview(sql,max_matches);rows=parse_preview_packet(packet,max_matches)
    if ([c['columnName'] for c in packet['data']['columns']]!=['name','object_type'] or
            len({row['name'] for row in rows})!=len(rows) or
            any(row['object_type']!='P' for row in rows)):
        raise ValueError('Unexpected procedure discovery identity')
    for row in rows:_catalog_name(row['name'])
    return {'state':'measured','identity':identity,'database':database,'schema':schema,
        'contains_identifier':contains_identifier,'modules':rows,'max_matches':max_matches,
        'selected_scope_complete':len(rows)<max_matches,'query_sha256':hashlib.sha256(sql.encode()).hexdigest(),
        'definition_executed':False,'database_modified':False,'writer_verified':False,
        'verification_scope':'visible procedure names only; no definitions returned, no writer or external ETL proof'}


def probe_foreign_keys(transport,*,database,schema,tables,max_rows=5000,approved_databases=None):
    """Read declared FK columns touching a bounded set, with a sentinel row.

    Flags describe catalog state, not measured uniqueness, data coverage, join
    direction or business equivalence. Outside endpoints require separate full
    schema capture before use in a closed generation evidence package.
    """
    database,schema=map(_identifier,(database,schema))
    if (not isinstance(tables,list) or not 1<=len(tables)<=20 or
            any(not isinstance(t,str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}',t) for t in tables)
            or len({t.casefold() for t in tables})!=len(tables)):
        raise ValueError('One to twenty distinct explicit table identifiers required')
    if type(max_rows) is not int or not 1<=max_rows<=5000:
        raise ValueError('Finite foreign key row budget required')
    identity=_identity(transport,database,approved_databases)
    names=','.join("N'"+name+"'" for name in sorted(tables))
    sql=(f"SELECT TOP ({max_rows+1}) fk.name AS fk_name,ps.name AS parent_schema,pt.name AS parent_table,"
        "pc.name AS parent_column,rs.name AS referenced_schema,rt.name AS referenced_table,"
        "rc.name AS referenced_column,fkc.constraint_column_id AS column_ordinal,"
        "fk.is_disabled AS is_disabled,fk.is_not_trusted AS is_not_trusted "
        f"FROM [{database}].sys.foreign_keys fk "
        f"JOIN [{database}].sys.foreign_key_columns fkc ON fkc.constraint_object_id=fk.object_id "
        f"JOIN [{database}].sys.tables pt ON pt.object_id=fkc.parent_object_id "
        f"JOIN [{database}].sys.schemas ps ON ps.schema_id=pt.schema_id "
        f"JOIN [{database}].sys.columns pc ON pc.object_id=pt.object_id AND pc.column_id=fkc.parent_column_id "
        f"JOIN [{database}].sys.tables rt ON rt.object_id=fkc.referenced_object_id "
        f"JOIN [{database}].sys.schemas rs ON rs.schema_id=rt.schema_id "
        f"JOIN [{database}].sys.columns rc ON rc.object_id=rt.object_id AND rc.column_id=fkc.referenced_column_id "
        f"WHERE (ps.name=N'{schema}' AND pt.name IN ({names})) OR (rs.name=N'{schema}' AND rt.name IN ({names})) "
        "ORDER BY ps.name,pt.name,fk.name,fkc.constraint_column_id")
    packet=transport._preview(sql,max_rows+1);rows=parse_preview_packet(packet,max_rows+1)
    columns=['fk_name','parent_schema','parent_table','parent_column','referenced_schema','referenced_table',
        'referenced_column','column_ordinal','is_disabled','is_not_trusted']
    if [c['columnName'] for c in packet['data']['columns']]!=columns:
        raise ValueError('Unexpected foreign key metadata shape')
    if len(rows)>max_rows:raise ValueError('Complete foreign key metadata exceeds row budget')
    selected={(schema.casefold(),t.casefold()) for t in tables};outside=set();seen=set()
    for row in rows:
        for name in columns[:7]:_catalog_name(row[name])
        endpoints={(row['parent_schema'].casefold(),row['parent_table'].casefold()),
            (row['referenced_schema'].casefold(),row['referenced_table'].casefold())}
        if not endpoints&selected:raise ValueError('Foreign key outside selected metadata scope')
        row['column_ordinal']=_metadata_integer(row['column_ordinal'],minimum=1,maximum=128)
        for name in ('is_disabled','is_not_trusted'):
            if type(row[name]) is bool:row[name]=int(row[name])  # Native SQL BIT, not an integer-budget input.
            row[name]=_metadata_integer(row[name],minimum=0,maximum=1)
        key=tuple(row[name] for name in ('parent_schema','parent_table','fk_name','column_ordinal'))
        if key in seen:raise ValueError('Duplicate foreign key column identity')
        seen.add(key)
        for prefix in ('parent','referenced'):
            pair=(row[prefix+'_schema'],row[prefix+'_table'])
            if tuple(v.casefold() for v in pair) not in selected:outside.add(pair)
    return {'state':'measured','identity':identity,'database':database,'schema':schema,'selected_tables':sorted(tables),
        'rows':rows,'complete':True,'max_rows':max_rows,'query_sha256':hashlib.sha256(sql.encode()).hexdigest(),
        'outside_selected_objects':[{'schema':s,'table':t} for s,t in sorted(outside)],
        'business_rows_read':False,'database_modified':False,'live_cardinality_verified':False,
        'business_mapping_verified':False,'application_relationships_complete':False,
        'verification_scope':'visible declared FK columns and flags only; no join, cardinality or business approval'}
