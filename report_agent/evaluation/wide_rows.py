"""Length-framed UTF-16 rows for previews with limited column counts.

One original row stays one transport row; never join independently read chunks.
All values already carry the exact serializer's NULL tag.
"""
import re
import sqlglot

TRANSPORT_COLUMN='__evoquery_row'
WIDE_THRESHOLD=80


def pack_projection(outer):
    def join(parts):
        if len(parts)==1:return parts[0]
        middle=len(parts)//2
        return '('+join(parts[:middle])+' + '+join(parts[middle:])+')'
    frames=[]
    for projection in outer.expressions:
        value=projection.this.sql(dialect='tsql')
        # The exact serializer always supplies a non-NULL tagged string. Each
        # frame starts as MAX Unicode before additions, avoiding 4000/8000-byte
        # truncation even on SQL Server versions predating CONCAT. Balance the
        # frame tree to bound parser/expression depth for wide result schemas.
        frames.append("(CONVERT(nvarchar(max),N'') + CONVERT(nvarchar(30),DATALENGTH("+
                      value+")/2) + N':' + ("+value+"))")
    expression=join(frames)+" AS "+TRANSPORT_COLUMN
    outer.set('expressions',sqlglot.parse_one('SELECT '+expression,read='tsql').expressions)
    return outer


def unpack_row(value,columns):
    if not isinstance(value,str):raise ValueError('Invalid framed row type')
    raw=value.encode('utf-16-le');position=0;result={}
    for column in columns:
        end=raw.find(b':\x00',position)
        if end<position or (end-position)%2:raise ValueError('Invalid frame header')
        header=raw[position:end].decode('utf-16-le')
        if not re.fullmatch(r'(?:0|[1-9][0-9]{0,9})',header):raise ValueError('Noncanonical frame length')
        start=end+2;stop=start+2*int(header)
        if stop>len(raw):raise ValueError('Truncated framed row')
        try:result[column['name']]=raw[start:stop].decode('utf-16-le')
        except UnicodeError as e:raise ValueError('Split UTF-16 frame') from e
        position=stop
    if position!=len(raw):raise ValueError('Extra framed row data')
    return result
