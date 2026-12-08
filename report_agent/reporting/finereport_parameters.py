"""Compile validated model SELECT into FineReport scalar parameter declarations.

Macro values stay inside escaped Unicode literals; no parameter becomes SQL code.
The installed FineReport engine must still verify macro evaluation before release.
"""
import sqlglot
from sqlglot import exp
from report_agent.execution.report_query_scope import validate_generation_query, LEGACY_SCOPE_MODE

_TYPES={'dates':'date','code':'nvarchar(max)','cinvtype':'nvarchar(max)','num':'bigint','year':'bigint','mon':'bigint','cn':'nvarchar(max)','cuscode':'nvarchar(max)'}
_MACRO_NAMES={'year':'Year','mon':'Mon','cn':'CN'}


def compile_finereport_query(sql, schema_refs, max_rows=20000, *, parameter_types=None, query_scope_mode=LEGACY_SCOPE_MODE,
                            namespace_bindings=None):
    validate_generation_query(sql,max_rows,'tsql',tuple(schema_refs),query_scope_mode=query_scope_mode)
    if namespace_bindings is not None:
        from .namespace_binding import bind_physical_namespaces
        sql=bind_physical_namespaces(sql,namespace_bindings,schema_refs,max_rows)
    tree=sqlglot.parse_one(sql,read='tsql')
    types=dict(_TYPES)
    macros=dict(_MACRO_NAMES)
    for key,value in (parameter_types or {}).items():
        if not isinstance(key,str) or not key.isidentifier() or value not in {'date','bigint','nvarchar(max)'}:
            raise ValueError('Unsupported report parameter type or name')
        types[key.casefold()]=value
        macros[key.casefold()]=key
    names=sorted({p.name.casefold() for p in tree.find_all(exp.Parameter)})
    if set(names)-set(types):
        raise ValueError('Unsupported report parameter')
    declarations=[]
    for name in names:
        # SUBSTITUTE replaces ALL apostrophes before the result enters SQL.
        literal="N'${SUBSTITUTE("+macros.get(name,name)+",\"'\",\"''\")}'"
        expression='TRY_CONVERT(date, '+literal+', 23)' if types[name]=='date' else 'TRY_CONVERT(bigint, '+literal+')' if types[name]=='bigint' else literal
        declarations.append('DECLARE @'+name+' '+types[name]+' = '+expression+';')
    return '\n'.join(declarations+[sql])
