"""Fixed linked column metadata bootstrap; no arbitrary remote SELECT/EXEC."""
import hashlib
import json
import re
import sqlglot
from sqlglot import exp
from .linked_server_inventory import probe_linked_server_inventory
from .registered_catalog import probe_registered_columns, _identifier


def probe_linked_columns(transport, *, server, database, tables, approved_routes, max_rows=5000, include_storage=False):
    if type(include_storage) is not bool:raise ValueError('Explicit storage metadata flag required')
    if not isinstance(server,str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,127}',server):
        raise ValueError('Invalid linked server identifier')
    database=_identifier(database)
    if not isinstance(approved_routes,list):raise ValueError('Explicit approved routes required')
    matches=[r for r in approved_routes if isinstance(r,dict) and r.get('server')==server and r.get('database')==database]
    if len(matches)!=1 or not isinstance(matches[0].get('data_source'),str) or not matches[0]['data_source']:
        raise ValueError('Unapproved or ambiguous linked route')
    inventory=probe_linked_server_inventory(transport)
    routes=[r for r in inventory['rows'] if r['name']==server and r['server_id']>0]
    if len(routes)!=1 or routes[0]['data_source']!=matches[0]['data_source']:
        raise ValueError('Linked route address mismatch')
    executed=[]
    class FixedMetadataRoute:
        def preflight(self):return transport.preflight()
        def _preview(self,sql,limit):
            tree=sqlglot.parse_one(sql,read='tsql');sources=list(tree.find_all(exp.Table))
            if len(sources)!=1 or (sources[0].catalog,sources[0].db,sources[0].name)!=(database,'INFORMATION_SCHEMA','COLUMNS'):
                raise ValueError('Invalid fixed column metadata route')
            # Only the already validated, closed metadata query is rerouted.
            target='['+server+'].['+database+'].INFORMATION_SCHEMA.COLUMNS'
            local='['+database+'].INFORMATION_SCHEMA.COLUMNS'
            if sql.count(local)!=1:raise ValueError('Invalid fixed metadata serialization')
            actual=sql.replace(local,target,1);executed.append(actual)
            return transport._preview(actual,limit)
    receipt=probe_registered_columns(FixedMetadataRoute(),database,tables,[database],max_rows=max_rows,include_storage=include_storage)
    if len(executed)!=1:raise ValueError('Incomplete linked column capture')
    receipt.update(state='measured',sql=executed[0],query_sha256=hashlib.sha256(executed[0].encode()).hexdigest(),
        server=server,route=routes[0],route_inventory_query_sha256=inventory['query_sha256'],
        verification_scope='remote column metadata only; not business data or semantics')
    receipt.pop('capture_sha256',None)
    receipt['capture_sha256']=hashlib.sha256(json.dumps(receipt,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    return receipt
