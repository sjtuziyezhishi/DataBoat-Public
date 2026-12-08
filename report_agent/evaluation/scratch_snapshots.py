"""Evaluator-only typed input snapshots for a separately owned scratch server.

No company connector, model call or credential is accepted here. The caller owns
the local transaction and grants input SELECT only after loading all snapshots.
Unsupported physical types fail rather than silently changing their semantics.
"""
import hashlib
import json
import math
import re
from datetime import date
from decimal import Decimal,InvalidOperation,localcontext


def identifier(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}',value):
        raise ValueError('Invalid snapshot identifier')
    return '['+value+']'


def column_identifier(value):
    # Physical source fields may contain Chinese names and a slash. Object/job
    # names keep the narrower ASCII grammar above; no executable punctuation is
    # admitted to either path.
    if (not isinstance(value,str) or not 1<=len(value)<=128
            or not (value[0].isalpha() or value[0]=='_')
            or any(not (c.isalnum() or c in '_/') for c in value)):
        raise ValueError('Invalid physical snapshot column identifier')
    return '['+value+']'


def column_type(column):
    kind=column['sql_type']
    if kind in ('int','bigint','smallint','tinyint','bit','date','float(53)'):return kind
    if re.fullmatch(r'datetime2\([0-7]\)',kind):return kind
    m=re.fullmatch(r'decimal\(([0-9]+),([0-9]+)\)',kind)
    if m and 1<=int(m[1])<=38 and 0<=int(m[2])<=int(m[1]):return kind
    m=re.fullmatch(r'(nvarchar|varchar|varbinary|char)\((max|[0-9]+)\)',kind)
    if m and (m[2]=='max' and m[1]!='char' or m[2]!='max' and 1<=int(m[2])<=(4000 if m[1]=='nvarchar' else 8000)):
        if m[1] in {'nvarchar','varchar','char'}:
            collation=column.get('collation')
            if not isinstance(collation,str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,127}',collation):
                raise ValueError('Explicit physical text collation required')
            return kind+' COLLATE '+collation
        return kind
    raise ValueError('Unsupported physical snapshot type')


def cell(value,column):
    kind=column['sql_type']
    if value is None:
        if column['nullable']:return None
        raise ValueError('NULL in nonnullable input')
    if kind in ('int','bigint','smallint','tinyint'):
        bounds={'int':(-2**31,2**31-1),'bigint':(-2**63,2**63-1),'smallint':(-32768,32767),'tinyint':(0,255)}
        if type(value) is not int or not bounds[kind][0]<=value<=bounds[kind][1]:
            raise ValueError('Invalid physical integer')
        return value
    if kind=='bit':
        if type(value) is not bool:raise ValueError('Invalid physical bit')
        return value
    if kind=='float(53)':
        if not isinstance(value,str):raise ValueError('Exact hexadecimal float string required')
        try:number=float.fromhex(value)
        except (ValueError,OverflowError):raise ValueError('Invalid exact float') from None
        if not math.isfinite(number) or number.hex()!=value:
            raise ValueError('Finite canonical IEEE binary64 value required')
        return number
    if kind=='date':
        if not isinstance(value,str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',value):raise ValueError('Invalid date')
        return date.fromisoformat(value)
    if kind.startswith('datetime2('):
        if not isinstance(value,str):raise ValueError('Exact datetime2 string required')
        match=re.fullmatch(r'(\d{4}-\d{2}-\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,7}))?',value)
        if not match:raise ValueError('Invalid datetime2 representation')
        date.fromisoformat(match[1])
        if int(match[2])>23 or int(match[3])>59 or int(match[4])>59 or len(match[5] or '')>int(kind[-2]):
            raise ValueError('Datetime2 exceeds actual time/precision')
        # Keep seven fractional digits: Python datetime would lose the last one.
        return value
    if kind.startswith('decimal('):
        if not isinstance(value,str):raise ValueError('Exact decimal string required')
        precision,scale=map(int,re.findall(r'\d+',kind))
        try:
            number=Decimal(value)
            with localcontext() as ctx:
                ctx.prec=80
                if not number.is_finite() or number!=number.quantize(Decimal(1).scaleb(-scale)) or abs(number)>=Decimal(10)**(precision-scale):
                    raise ValueError('Decimal exceeds physical precision/scale')
        except InvalidOperation:raise ValueError('Invalid exact decimal') from None
        return number
    limit=kind.split('(',1)[1][:-1]
    if kind.startswith('nvarchar('):
        if not isinstance(value,str):raise ValueError('Invalid physical Unicode text')
        size=len(value.encode('utf-16-le'))//2
        output=value
    else:
        if not isinstance(value,str) or not re.fullmatch(r'(?:[0-9A-F]{2})*',value):raise ValueError('Invalid exact binary')
        output=bytes.fromhex(value);size=len(output)
        if kind.startswith('char(') and size!=int(limit):raise ValueError('Exact fixed-width character bytes required')
    if limit!='max' and size>int(limit):raise ValueError('Physical field width exceeded')
    return output


def compile_snapshot(raw,*,expected_sha256,source_id,context,table,max_rows):
    if not isinstance(raw,bytes) or len(raw)>64*1024*1024 or hashlib.sha256(raw).hexdigest()!=expected_sha256:
        raise ValueError('Snapshot artifact binding mismatch')
    if type(max_rows) is not int or not 1<=max_rows<=100000:raise ValueError('Finite snapshot budget required')
    packet=json.loads(raw)
    frozen=lambda value:json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False)
    if packet.get('source_id')!=source_id or not source_id or frozen(packet.get('context'))!=frozen(context):
        raise ValueError('Snapshot source/context mismatch')
    rows=packet['rows'];columns=packet['columns']
    if packet.get('complete') is not True or packet.get('truncated') is not False or type(packet.get('exact_row_count')) is not int or packet['exact_row_count']!=len(rows) or len(rows)>max_rows:
        raise ValueError('Incomplete or oversized snapshot')
    if not columns or len(columns)>1024:raise ValueError('Invalid snapshot column budget')
    names=[c['name'] for c in columns]
    if len({n.casefold() for n in names})!=len(names):raise ValueError('Ambiguous snapshot columns')
    definitions=[]
    for column in columns:
        if type(column['nullable']) is not bool:raise ValueError('Explicit nullability required')
        definitions.append(column_identifier(column['name'])+' '+column_type(column)+(' NULL' if column['nullable'] else ' NOT NULL'))
    target='[inputs].'+identifier(table)
    converted=[]
    for row in rows:
        if not isinstance(row,list) or len(row)!=len(columns):raise ValueError('Snapshot row width mismatch')
        converted.append(tuple(cell(v,c) for v,c in zip(row,columns)))
    return {'create_sql':'CREATE TABLE '+target+' ('+','.join(definitions)+')',
        'insert_sql':'INSERT INTO '+target+' ('+','.join(map(column_identifier,names))+') VALUES ('+','.join('?' for _ in columns)+')',
        'rows':tuple(converted),'source_sha256':expected_sha256,'raw':raw,'source_id':source_id,
        'context':context,'table':table,'max_rows':max_rows}


def load_snapshot(cursor,plan,*,database,port):
    if not isinstance(database,str) or not re.fullmatch(r'evoq_job_[a-f0-9]{6,32}',database):
        raise ValueError('An explicit owned scratch job database is required')
    if type(port) is not int or not 1024<=port<=65535:
        raise ValueError('An explicit scratch instance port is required')
    # Derive SQL again; never execute caller-supplied SQL from a mutable plan.
    checked=compile_snapshot(plan['raw'],expected_sha256=plan['source_sha256'],source_id=plan['source_id'],
        context=plan['context'],table=plan['table'],max_rows=plan['max_rows'])
    identity=cursor.execute("SELECT DB_NAME(), CONVERT(nvarchar(128),CONNECTIONPROPERTY('local_net_address')), CONVERT(int,CONNECTIONPROPERTY('local_tcp_port'))").fetchone()
    if identity is None or tuple(identity)!=(database,'127.0.0.1',port):
        raise ValueError('Snapshot loader requires the local scratch job database')
    cursor.execute(checked['create_sql'])
    if checked['rows']:cursor.executemany(checked['insert_sql'],checked['rows'])
    return {'state':'snapshot_loaded','database':database,'source_sha256':checked['source_sha256'],
        'row_count':len(checked['rows']),'business_correctness_verified':False}
