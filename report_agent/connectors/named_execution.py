"""Typed execution preserving each logical T-SQL parameter exactly once.

Only the validated, bounded SELECT is supplied to sp_executesql. The transport
wrapper is fixed application code, never model SQL, and never relaxes the gate.
"""
import datetime
from decimal import Decimal
import math
import re
import sqlglot
from sqlglot import exp
from report_agent.execution.shared_validation import validate_evidenced_read_only_sql


def _sql_type(value):
    if value is None or isinstance(value,str):return 'nvarchar(max)'
    if isinstance(value,bool):return 'bit'
    if isinstance(value,datetime.datetime):
        if value.tzinfo is not None:raise ValueError('timezone-aware parameter requires explicit conversion')
        return 'datetime2(7)'
    if isinstance(value,datetime.date):return 'date'
    if isinstance(value,int):
        if not -(2**63)<=value<2**63:raise ValueError('integer parameter exceeds bigint')
        return 'bigint'
    if isinstance(value,float) and math.isfinite(value):return 'float'
    if isinstance(value,Decimal) and value.is_finite():
        scale=max(0,-value.as_tuple().exponent);precision=max(1,len(value.as_tuple().digits)+max(0,value.as_tuple().exponent),scale)
        if precision>38:raise ValueError('decimal parameter exceeds SQL precision')
        return f'decimal({precision},{scale})'
    raise ValueError('unsupported parameter type')


def prepare_named_readonly_execution(sql,parameters,schema_refs,max_rows,*,marker='?'):
    if marker not in {'?','%s'}:raise ValueError('unsupported driver marker')
    validate_evidenced_read_only_sql(sql,max_rows,'tsql',tuple(schema_refs))
    tree=sqlglot.parse_one(sql,read='tsql')
    names=sorted({p.name.casefold() for p in tree.find_all(exp.Parameter)})
    normalized={}
    for key,value in parameters.items():
        name=str(key).lstrip('@').casefold()
        if not re.fullmatch(r'[a-z_][a-z0-9_]*',name) or name in normalized:
            raise ValueError('invalid/duplicate named parameter')
        normalized[name]=value
    if any(name not in normalized for name in names):raise ValueError('missing named parameter')
    if not names:return sql,()
    declarations=', '.join('@'+name+' '+_sql_type(normalized[name]) for name in names)
    values=(sql,declarations,*(normalized[name] for name in names))
    return 'EXEC sys.sp_executesql '+', '.join(marker for _ in values),values
