"""Registered SELECT execution using a pinned, live linked metadata capture.

Unlike dual-native proof routes, this explicitly attests linked metadata only.
It does not claim independent native verification or business equivalence.
"""
from pathlib import Path
import json
import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope
from .registered_native import RegisteredNativeReadonlyTransport
from .linked_server_inventory import probe_linked_server_inventory
from report_agent.requirements.contracts import artifact_hash
from report_agent.execution.registered_namespaces import validate_registered_read_only_sql

class CapturedLinkedReadonlyTransport(RegisteredNativeReadonlyTransport):
    def __init__(self,config,*,catalog,route,connect=None):
        super().__init__(config,catalog=catalog,connect=connect)
        capture=json.loads(Path(route['capture_file']).read_text(encoding='utf8'))
        if artifact_hash(capture)!=route['capture_sha256'] or capture.get('server')!=route['server'] or capture.get('database')!=route['database'] or capture.get('route',{}).get('data_source')!=route['data_source']:
            raise ValueError('Linked catalogue capture binding changed')
        for key,columns in catalog._entries.items():
            rows=[r for r in capture['rows'] if r['TABLE_NAME'].casefold()==key[2]]
            if key[:2]!=(route['database'].casefold(),'dbo') or tuple(r['COLUMN_NAME'].casefold() for r in rows)!=columns or tuple(r['DATA_TYPE'] for r in rows)!=catalog._types[key]:
                raise ValueError('Linked catalogue resource mismatch')
        self.route=route

    def fetch(self,sql,limit):
        if type(limit) is not int or not 1<=limit<=5001:raise ValueError('Invalid row budget')
        validated=validate_registered_read_only_sql(sql,limit,self.catalog,default_database=self.config['database'])
        if not validated.resource_names:return super().fetch(sql,limit)
        inventory=probe_linked_server_inventory(self)['rows']
        matches=[r for r in inventory if r['name']==self.route['server'] and r['data_source']==self.route['data_source'] and r['server_id']>0]
        if len(matches)!=1:raise ValueError('Linked catalogue endpoint changed')
        tree=sqlglot.parse_one(sql,read='tsql');seen=set()
        # Execute same-database joins/aggregates at that verified source. Four-
        # part distributed plans may transfer entire child tables before SUM.
        # The *inner* SQL has already passed the complete registered SELECT gate;
        # neither opaque model SQL nor user-provided OPENQUERY is accepted.
        remote_sql=tree.sql(dialect='tsql',comments=False)
        # A bounded report probe may wrap the authored CTE/subquery. Inspect
        # every SELECT so that wrapper does not move remote joins/functions
        # onto the gateway. Literal text and window-only queries do not opt in.
        joined_or_grouped=any(isinstance(node,exp.Select) and
            bool(node.args.get('joins') or node.args.get('group')) for node in tree.walk())
        pushdown=joined_or_grouped and len(remote_sql.encode('utf8'))<=7900
        for scope in traverse_scope(tree):
            for source in scope.sources.values():
                if not isinstance(source,exp.Table) or id(source) in seen:continue
                seen.add(id(source))
                if (source.catalog or self.config['database']).casefold()!=self.route['database'].casefold():raise ValueError('Mixed catalogue query forbidden')
                if pushdown:continue
                source.set('this',exp.Dot(this=exp.to_identifier(source.db or 'dbo',quoted=True),expression=exp.to_identifier(source.name,quoted=True)))
                source.set('db',exp.to_identifier(self.route['database'],quoted=True));source.set('catalog',exp.to_identifier(self.route['server'],quoted=True))
        from .preview_protocol import parse_preview_packet
        if pushdown:
            server='['+self.route['server'].replace(']',']]')+']'
            wrapped='SELECT TOP ('+str(limit)+') * FROM OPENQUERY('+server+", '"+remote_sql.replace("'","''")+"')"
            return parse_preview_packet(self._preview(wrapped,limit),limit)
        return parse_preview_packet(self._preview(tree.sql(dialect='tsql',comments=False),limit),limit)
