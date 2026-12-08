"""Shared preview response protocol; never turn an unknown failure into a cause."""
import re


def _message(packet):
    parts=[]
    for key in ('errorMsg','errorMessage','message'):
        value=packet.get(key)
        if isinstance(value,str):parts.append(value)
    text='\n'.join(parts)[:8000]
    text=re.sub(r'''(?i)(password|pwd|token|secret|authorization)\s*[:=]\s*(?:"[^"]*"|'[^']*'|Bearer\s+[^\s;,]+|[^\s;,]+)''',
                r'\1=[REDACTED]',text)
    return text


class PreviewExecutionError(ValueError):
    def __init__(self,category,*,code=None,message=''):
        self.diagnostic={'category':category,'upstream_code':str(code)[:80] if code is not None else None,
                         'server_message':message}
        super().__init__('Preview failed: '+category+(' (response shape)' if category=='response_protocol_error' else '')
                         +(' ['+str(code)[:80]+']' if code is not None else ''))


class EvidenceTransportUnavailable(RuntimeError):
    def __init__(self,message='Preview transport unavailable',*,code=None):
        self.diagnostic={'category':'transport_unavailable','upstream_code':code}
        super().__init__(message)


def parse_preview_packet(packet,limit):
    if not isinstance(packet,dict):raise PreviewExecutionError('response_protocol_error')
    code=packet.get('errorCode')
    if code in {'client_timeout','transport_failure'}:
        raise EvidenceTransportUnavailable(code=code)
    if code:
        text=_message(packet);lower=text.casefold()
        category='upstream_unclassified'
        if re.search(r'permission.{0,160}denied|denied.{0,160}permission|拒绝.{0,180}权限',lower,re.S):category='sql_permission_denied'
        elif 'invalid column name' in lower or '列名' in lower and '无效' in lower:category='sql_unknown_column'
        elif 'invalid object name' in lower or '对象名' in lower and '无效' in lower:category='sql_unknown_object'
        elif str(code)=='21300070':category='preview_column_limit'
        elif (str(code)=='12400002' or
              re.search(r'(?:错误代码|error\s+code)\s*[:：]?\s*12400002\b',text,re.I)
              and re.search(r'注册码|注册限制|licen[cs]e',text,re.I)):
            category='license_restriction'
        raise PreviewExecutionError(category,code=code,message=text)
    data=packet.get('data')
    if not isinstance(data,dict) or not isinstance(data.get('columns'),list):
        raise PreviewExecutionError('response_protocol_error')
    cols=data['columns'];rows=data.get('rows')
    if any(not isinstance(c,dict) or not isinstance(c.get('columnName'),str) or not c['columnName'] for c in cols):
        raise PreviewExecutionError('response_protocol_error')
    names=[c['columnName'] for c in cols]
    if not isinstance(rows,list) or len(rows)>limit or len(names)!=len(set(names)):
        raise PreviewExecutionError('response_protocol_error')
    if any(not isinstance(row,list) or len(row)!=len(names) for row in rows):
        raise PreviewExecutionError('response_protocol_error')
    return [dict(zip(names,row)) for row in rows]
