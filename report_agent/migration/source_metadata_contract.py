"""Derive source output names from exact CPT and administrator-owned metadata.

No SQL is executed. Captured physical columns are not blindly reused as query
outputs: projection order and aliases are resolved from each original SELECT.
"""
import hashlib,json
import sqlglot
from sqlglot import exp
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope
from report_agent.ingestion.finereport_xml import parse_finereport_xml
from report_agent.execution.projection import expand_simple_stars


def _hash(value):return hashlib.sha256(value).hexdigest()


def derive_source_contracts(raw, captures):
    nodes=[n for n in parse_finereport_xml(raw).findall('./TableDataMap/TableData') if n.find('Query') is not None]
    names=[n.get('name') for n in nodes]
    if len(set(names))!=len(names) or set(captures)!=set(names):
        raise ValueError('Exact per-dataset source captures required')
    result=[]
    for node in nodes:
        name=node.get('name');spec=captures[name];receipt=spec['receipt']
        payload={k:v for k,v in receipt.items() if k!='capture_sha256'}
        fingerprint=_hash(json.dumps(payload,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode())
        if (receipt.get('capture_sha256')!=fingerprint or receipt.get('complete') is not True
            or receipt.get('state')!='measured' or receipt.get('schema')!='dbo'
            or receipt.get('server')!=spec['server'] or receipt.get('database')!=spec['database']
            or node.findtext('./Connection/DatabaseName')!=spec['connection_name']):
            raise ValueError('Source metadata identity or fingerprint mismatch')
        rows=receipt['rows'];resources=[];schema={}
        for table in receipt['tables']:
            fields=[r for r in rows if r['TABLE_NAME']==table]
            if not fields:raise ValueError('Missing source table columns')
            resources.append({'database':spec['database'],'schema':'dbo','table':table,
                'columns':[{'name':r['COLUMN_NAME'],'type':r['DATA_TYPE'],'ordinal_position':r['ORDINAL_POSITION']} for r in fields]})
            schema[table.casefold()]={r['COLUMN_NAME'].casefold():r['DATA_TYPE'] for r in fields}
        sql=''.join(node.find('Query').itertext())
        try:
            trees=sqlglot.parse(sql,read='tsql')
            if len(trees)!=1 or not isinstance(trees[0],exp.Select):raise ValueError('One source SELECT required')
            tree=trees[0]
            if any(isinstance(n,(exp.DML,exp.DDL,exp.Into,exp.Command)) for n in tree.walk()):
                raise ValueError('Executable source program cannot define a static contract')
            for scope in traverse_scope(tree):
                if isinstance(scope.expression,exp.Select) and any(
                    not isinstance(p,(exp.Alias,exp.Column,exp.Star)) for p in scope.expression.expressions):
                    raise ValueError('Source expressions require explicit output aliases')
                for source in scope.sources.values():
                    if not isinstance(source,exp.Table):continue
                    if (not isinstance(source.this,exp.Identifier) or source.catalog and source.catalog.casefold()!=spec['database'].casefold()
                        or source.db and source.db.casefold()!='dbo' or source.name.casefold() not in schema):
                        raise ValueError('Uncaptured source resource')
                    source.set('catalog',None)
            expanded=expand_simple_stars(tree,resources,spec['database'])
            columns=[e.alias_or_name for e in expanded.expressions]
            if not columns or any(not c or c=='*' for c in columns) or len(set(c.casefold() for c in columns))!=len(columns):
                raise ValueError('Unresolved source output names')
            qualify(expanded.copy(),dialect='tsql',schema=schema,validate_qualify_columns=True)
        except sqlglot.errors.SqlglotError as e:
            raise ValueError('Source outputs cannot be derived from measured metadata') from e
        result.append({'dataset_name':name,'columns':columns,'verified':True,
            'source_cpt_sha256':_hash(raw),'source_sql_sha256':_hash(sql.encode()),
            'metadata_capture_sha256':fingerprint,
            'scope':'static output names from exact source SELECT and measured metadata; no execution or business equivalence'})
    return result
