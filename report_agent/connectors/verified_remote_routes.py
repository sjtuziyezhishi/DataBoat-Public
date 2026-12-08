"""Explicit physical routing backed by independently captured column metadata.

This does not approve business semantics or claim remote SELECT permission.
Logical SQL still passes the complete registered read-only gate before routing.
"""
import hashlib,json,re
from pathlib import Path
import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope


def _capture(path,digest,wrapped):
    raw=Path(path).read_bytes()
    if hashlib.sha256(raw).hexdigest()!=digest:raise ValueError('Remote route proof changed')
    packet=json.loads(raw)
    if packet.get('state')!='measured':raise ValueError('Remote route proof was not measured')
    value=packet['capture'] if wrapped else packet
    payload={k:v for k,v in value.items() if k!='capture_sha256'}
    actual=hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    if value.get('capture_sha256')!=actual or value.get('complete') is not True:
        raise ValueError('Invalid remote route capture fingerprint/completeness')
    return value


class VerifiedRemoteRoutes:
    def __init__(self,routes,catalog):
        if not isinstance(routes,list):raise ValueError('Explicit remote route list required')
        self.routes={};self.provenance=[];self.endpoints={}
        for route in routes:
            key=tuple(catalog._identifier(route[k]) for k in ('database','schema','table'))
            if key in self.routes or key not in catalog._entries:raise ValueError('Duplicate or unregistered remote resource')
            server=route['server'];catalog._identifier(server)
            native=_capture(route['native_capture_file'],route['native_capture_sha256'],True)
            linked=_capture(route['linked_capture_file'],route['linked_capture_sha256'],False)
            endpoint=native.get('identity',{}).get('endpoint')
            if not isinstance(endpoint,str) or not endpoint:raise ValueError('Missing native endpoint identity')
            if (linked.get('server')!=server or linked.get('route',{}).get('name')!=server
                or linked.get('route',{}).get('data_source')!=native.get('identity',{}).get('endpoint')):
                raise ValueError('Remote endpoint identities do not match')
            for capture in (native,linked):
                if capture.get('database')!=route['database'] or capture.get('schema')!=route['schema']:
                    raise ValueError('Remote namespace mismatch')
            a=[r for r in native['rows'] if r['TABLE_NAME']==route['table']]
            b=[r for r in linked['rows'] if r['TABLE_NAME']==route['table']]
            if not a or a!=b:raise ValueError('Native/linked resource metadata differs')
            if tuple(r['COLUMN_NAME'].casefold() for r in a)!=catalog._entries[key]:
                raise ValueError('Registered columns differ from route evidence')
            for row,declared in zip(a,catalog._types[key]):
                base=declared.lower().partition('(')[0].strip()
                aliases={'integer':'int','numeric':'decimal'}
                if aliases.get(base,base)!=aliases.get(row['DATA_TYPE'].lower(),row['DATA_TYPE'].lower()):
                    raise ValueError('Registered column types differ from route evidence')
                if base in {'decimal','numeric'} and '(' in declared:
                    match=re.fullmatch(r'\s*(?:decimal|numeric)\s*\(\s*(\d+)\s*,\s*(\d+)\s*\)\s*',declared,re.I)
                    if not match or tuple(map(int,match.groups()))!=(row.get('NUMERIC_PRECISION'),row.get('NUMERIC_SCALE')):
                        raise ValueError('Registered numeric types differ from route precision/scale')
            self.routes[key]=server
            if server in self.endpoints and self.endpoints[server]!=endpoint:raise ValueError('Conflicting remote endpoint identities')
            self.endpoints[server]=endpoint
            self.provenance.append({k:route[k] for k in ('server','database','schema','table','native_capture_sha256','linked_capture_sha256')})

    def rewrite(self,sql,default_database):
        tree=sqlglot.parse_one(sql,read='tsql')
        seen=set()
        for scope in traverse_scope(tree):
            for source in scope.sources.values():
                if not isinstance(source,exp.Table):continue
                if id(source) in seen:continue
                seen.add(id(source))
                if not isinstance(source.this,exp.Identifier):raise ValueError('Unvalidated linked source')
                key=((source.catalog or default_database).casefold(),(source.db or 'dbo').casefold(),source.name.casefold())
                server=self.routes.get(key)
                if server:
                    source.set('this',exp.Dot(this=exp.to_identifier(source.db or 'dbo',quoted=True),
                        expression=exp.to_identifier(source.name,quoted=True)))
                    source.set('db',exp.to_identifier(source.catalog or default_database,quoted=True))
                    source.set('catalog',exp.to_identifier(server,quoted=True))
        return tree.sql(dialect='tsql',comments=False)

    def rewrite_pushdown(self,sql,default_database):
        """Opt-in dispatch after the ordinary registered SELECT gate.

        OPENQUERY has an 8 KB literal limit and codepage-dependent strings.
        Refuse oversized/non-ASCII or mixed/local routes instead of changing
        expressions or silently evaluating target functions on the host.
        """
        statements=sqlglot.parse(sql,read='tsql')
        if len(statements)!=1 or not isinstance(statements[0],exp.Select):
            raise ValueError('One validated SELECT required for query dispatch')
        tree=statements[0];servers=set();seen=set()
        for scope in traverse_scope(tree):
            for source in scope.sources.values():
                if not isinstance(source,exp.Table) or id(source) in seen:continue
                seen.add(id(source))
                if not isinstance(source.this,exp.Identifier):raise ValueError('Unvalidated remote source')
                key=((source.catalog or default_database).casefold(),(source.db or 'dbo').casefold(),source.name.casefold())
                if key not in self.routes:raise ValueError('Whole-query dispatch requires every source on one verified remote server')
                servers.add(self.routes[key])
                source.set('catalog',exp.to_identifier(source.catalog or default_database,quoted=True))
                source.set('db',exp.to_identifier(source.db or 'dbo',quoted=True))
                source.set('this',exp.to_identifier(source.name,quoted=True))
        if len(servers)!=1:raise ValueError('Whole-query dispatch requires one verified remote server')
        remote=tree.sql(dialect='tsql',comments=False)
        if not remote.isascii() or len(remote.encode('ascii'))>7900:
            raise ValueError('Whole-query dispatch exceeds ASCII/8KB literal boundary')
        server=next(iter(servers))
        return "SELECT * FROM OPENQUERY(["+server+"], '"+remote.replace("'","''")+"')"

    def uses_remote(self,sql,default_database):
        tree=sqlglot.parse_one(sql,read='tsql')
        return any(isinstance(source,exp.Table) and isinstance(source.this,exp.Identifier)
            and ((source.catalog or default_database).casefold(),(source.db or 'dbo').casefold(),source.name.casefold()) in self.routes
            for scope in traverse_scope(tree) for source in scope.sources.values())

    def verify_inventory(self,rows):
        for server,endpoint in self.endpoints.items():
            matches=[r for r in rows if r.get('name')==server and r.get('server_id',0)>0]
            if len(matches)!=1 or matches[0].get('data_source')!=endpoint:
                raise ValueError('Live linked route differs from frozen endpoint')
