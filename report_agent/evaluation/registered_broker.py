"""Trusted registered-resource CPT executor; no CPT scripts or database writes.

Configuration belongs to the administrator. Requests follow result_job's single
view executor protocol. Reference artifacts are fixed by CPT and query digests.
"""
import argparse
import datetime
import decimal
import hashlib
import json
import re
from pathlib import Path

import sqlglot
from sqlglot import exp
from report_agent.ingestion.finereport_xml import parse_finereport_xml
from report_agent.connectors.registered_finereport import RegisteredFineReportReadonlyTransport
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog, validate_registered_read_only_sql
from report_agent.evaluation.result_types import infer_output_types

POLICY = 'original-query-relation-completeness-v2'


def bind_scalars(sql, parameters):
    """Only whole quoted scalar macros; expressions and unquoted macros fail."""
    def replace(match):
        name=match.group(1)
        if name not in parameters:raise ValueError('Missing explicit parameter')
        value=parameters[name]
        if not isinstance(value,str):raise ValueError('Explicit string scalar required')
        return "N'"+value.replace("'","''")+"'"
    sql=re.sub(r"(?<![\w])N?'\$\{([A-Za-z_][A-Za-z0-9_]*)\}'",replace,sql,flags=re.I)
    if '${' in sql:raise ValueError('Unsupported FineReport expression')
    return sql

def _bind_compiler_parameters(sql, parameters):
    """Recognize only exact declarations emitted by our FineReport compiler."""
    bindings={}
    while sql.lstrip().upper().startswith('DECLARE '):
        line,separator,rest=sql.lstrip().partition('\n')
        m=re.fullmatch(r'DECLARE @([A-Za-z_][A-Za-z0-9_]*) (nvarchar\(max\)|bigint|date) = (.*);',line)
        if not m or not separator:raise ValueError('Unsupported declaration or dynamic SQL')
        variable,kind,expression=m.groups()
        macro=re.search(r'SUBSTITUTE\(([A-Za-z_][A-Za-z0-9_]*),',expression)
        if not macro:raise ValueError('Unsupported declaration value')
        name=macro.group(1)
        literal="N'${SUBSTITUTE("+name+",\"'\",\"''\")}'"
        expected='TRY_CONVERT(date, '+literal+', 23)' if kind=='date' else 'TRY_CONVERT(bigint, '+literal+')' if kind=='bigint' else literal
        if expression!=expected or name not in parameters or variable.casefold() in bindings:raise ValueError('Compiler declaration binding mismatch')
        value=parameters[name]
        if not isinstance(value,str):raise ValueError('Explicit string scalar required')
        node=exp.National(this=value)
        if kind!='nvarchar(max)':node=exp.TryCast(this=node,to=exp.DataType.build(kind,dialect='tsql'))
        bindings[variable.casefold()]=node;sql=rest
    sql=bind_scalars(sql,parameters)
    from report_agent.execution.function_policy import validate_charindex_arity
    validate_charindex_arity(sql)
    try:trees=sqlglot.parse(sql,read='tsql')
    except sqlglot.errors.SqlglotError as exc:raise ValueError('Unsupported static scalar batch syntax') from exc
    if len(trees)!=1 or not isinstance(trees[0],exp.Select):raise ValueError('Static single SELECT required')
    def replace(node):
        if isinstance(node,exp.Parameter):
            if node.name.casefold() not in bindings:raise ValueError('Unbound SQL variable')
            return bindings[node.name.casefold()].copy()
        return node
    return trees[0].transform(replace).sql(dialect='tsql')


def _assignment_type(kind):
    if not isinstance(kind, exp.DataType):raise ValueError('Static scalar declaration type required')
    text=kind.sql(dialect='tsql').upper()
    match=re.fullmatch(r'(N?VARCHAR|N?CHAR)(?:\((MAX|\d+)\))?',text)
    if match:
        base,length=match.groups()
        if length is None:return exp.DataType.build(base+'(1)',dialect='tsql')
        if length=='MAX':
            if base not in {'VARCHAR','NVARCHAR'}:raise ValueError('Unsupported MAX scalar type')
        elif not 1<=int(length)<=(4000 if base.startswith('N') else 8000):
            raise ValueError('Invalid scalar declaration length')
        return kind.copy()
    match=re.fullmatch(r'(DECIMAL|NUMERIC)(?:\((\d+)(?:,\s*(\d+))?\))?',text)
    if match:
        _,precision,scale=match.groups();precision=int(precision or 18);scale=int(scale or 0)
        if not 1<=precision<=38 or not 0<=scale<=precision:raise ValueError('Invalid scalar numeric precision')
        return exp.DataType.build('DECIMAL('+str(precision)+','+str(scale)+')',dialect='tsql')
    if text in {'BIT','TINYINT','SMALLINT','INT','INTEGER','BIGINT','DATE','DATETIME','SMALLDATETIME'} or re.fullmatch(r'(DATETIME2|TIME)(?:\([0-7]\))?',text):
        return kind.copy()
    raise ValueError('Unsupported static declaration type')


def bind_static_parameters(sql, parameters):
    """AST-only bounded DECLARE/SET prefix, followed by exactly one SELECT.

    SET NOCOUNT ON is protocol-only. Each variable can receive one static
    assignment; its CAST retains declared length/precision and failure semantics.
    Reassignment, expressions beyond literal/cast scalars and control flow block.
    """
    sql=bind_scalars(sql,parameters)
    try:trees=sqlglot.parse(sql,read='tsql')
    except sqlglot.errors.SqlglotError as exc:raise ValueError('Unsupported static scalar batch syntax') from exc
    if len(trees)>100:raise ValueError('Static prefix statement budget exceeded')
    trees=[tree for tree in trees if tree is not None and not (isinstance(tree,exp.Semicolon) and not tree.args)]
    if not trees or not isinstance(trees[-1],exp.Select):
        raise ValueError('Static prefix must end with exactly one SELECT')
    bindings={};types={};assigned=set()
    def literal(node):
        if isinstance(node,(exp.Literal,exp.National,exp.Null)):return node.copy()
        if isinstance(node,exp.Neg) and isinstance(node.this,exp.Literal) and not node.this.is_string:return node.copy()
        if isinstance(node,exp.Parameter) and node.name.casefold() in bindings:return bindings[node.name.casefold()].copy()
        if type(node) is exp.Cast:return exp.Cast(this=literal(node.this),to=_assignment_type(node.args.get('to')))
        raise ValueError('Only static literal scalar assignments supported')
    def assign(name,node):
        if name not in types or name in assigned:raise ValueError('Undeclared or reassigned scalar variable')
        bindings[name]=exp.Cast(this=literal(node),to=types[name].copy());assigned.add(name)
    for statement in trees[:-1]:
        if isinstance(statement,exp.Declare):
            for item in statement.expressions:
                if not isinstance(item.this,exp.Parameter):raise ValueError('Only scalar variables may be declared')
                name=item.this.name.casefold()
                if name in types or len(types)>=32:raise ValueError('Duplicate or excessive scalar declarations')
                types[name]=_assignment_type(item.args.get('kind'))
                bindings[name]=exp.Cast(this=exp.Null(),to=types[name].copy())
                if item.args.get('default') is not None:assign(name,item.args['default'])
        elif isinstance(statement,exp.Set) and len(statement.expressions)==1:
            item=statement.expressions[0].this
            if not isinstance(item,exp.EQ):raise ValueError('Unsupported SET statement')
            if isinstance(item.this,exp.Parameter):assign(item.this.name.casefold(),item.expression)
            elif (isinstance(item.this,exp.Column) and not item.this.table and item.this.name.upper()=='NOCOUNT'
                  and isinstance(item.expression,exp.Var) and item.expression.name.upper()=='ON'):
                continue
            else:raise ValueError('Only scalar SET and SET NOCOUNT ON supported')
        else:raise ValueError('Unsupported statement in static prefix')
    select=trees[-1]
    refs={p.name.casefold() for p in select.find_all(exp.Parameter)}
    if set(types)-refs:raise ValueError('Unused scalar declarations cannot be silently removed')
    def replace(node):
        if isinstance(node,exp.Parameter):
            if node.name.casefold() not in bindings:raise ValueError('Unbound SQL variable')
            return bindings[node.name.casefold()].copy()
        return node
    return select.transform(replace).sql(dialect='tsql')


def bind_compiled_parameters(sql, parameters):
    if '${SUBSTITUTE(' in sql:
        # Exact compiler declarations contain FineReport expressions, not yet
        # native T-SQL literals. Their existing strict binder checks the raw
        # SELECT arity before its first AST parse, after scalar substitution.
        return _bind_compiler_parameters(sql,parameters)
    from report_agent.execution.function_policy import validate_charindex_arity
    validate_charindex_arity(sql)
    return bind_static_parameters(sql,parameters)

def bounded_select(sql, budget):
    if type(budget) is not int or not 1<=budget<=5000:raise ValueError('Invalid full-result budget')
    # FineReport encoded identifiers must be decoded by an independently verified
    # official codec. Never remove the suffix by heuristic replacement.
    if re.search(r'\]A\b',sql):raise ValueError('Unverified FineReport identifier encoding')
    trees=sqlglot.parse(sql,read='tsql')
    if len(trees)!=1 or not isinstance(trees[0],exp.Select):raise ValueError('Static single SELECT required')
    tree=trees[0]
    if any(isinstance(n, (exp.Into,exp.Insert,exp.Update,exp.Delete,exp.Command)) for n in tree.walk()):raise ValueError('Read-only SELECT required')
    bound=tree.args.get('limit')
    if bound:
        options=bound.args.get('limit_options')
        if (options and (options.args.get('percent') or options.args.get('with_ties'))) or bound.args.get('percent') or bound.args.get('with_ties') or not isinstance(bound.expression,exp.Literal) or not bound.expression.is_int:raise ValueError('Fixed authored TOP required')
        inner=tree.copy();with_clause=inner.args.pop('with_',None)
        outer=sqlglot.parse_one('SELECT TOP ('+str(budget+1)+') * FROM ('+inner.sql(dialect='tsql').rstrip(';')+') AS benchmark_relation',read='tsql')
        if with_clause:outer.set('with_',with_clause)
        return outer.sql(dialect='tsql')
    return tree.limit(budget+1).sql(dialect='tsql')

def _wrapper_options(inner):
 options=inner.args.pop('options',None)
 for option in options or []:
  value=option.expression
  if (not isinstance(option,exp.QueryOption) or not isinstance(option.this,exp.Var) or option.this.name.upper()!='MAXRECURSION'
      or not isinstance(value,exp.Literal) or not value.is_int or not 0<=int(value.this)<=32767):
   raise ValueError('Unsupported result query option')
 return options


def serialize_query(tree,cols,budget):
 inner=tree.copy()
 options=_wrapper_options(inner)
 # This executor rejects ordered evaluation. A final unbounded ORDER BY does
 # not affect the relation's multiset; omit it on the wrapper copy instead of
 # injecting OFFSET, which older registered SQL Servers cannot execute. Authored
 # TOP/OFFSET and their ordering stay intact because they select actual rows.
 if inner.args.get('order') and not inner.args.get('limit') and not inner.args.get('offset'):inner.set('order',None)
 quote=lambda n:'['+n.replace(']',']]')+']'
 output=[]
 for c in cols:
  n=quote(c['name']);k=c['type'];e='CONVERT(nvarchar(max), '+n+')'
  if k in ['decimal','integer','boolean']:e='CONVERT(nvarchar(100), '+n+')'
  elif k in ['date','datetime']:e='CONVERT(nvarchar(50), '+n+', 126)'
  elif k=='binary':e='CONVERT(varchar(max), '+n+', 2)'
  output.append("CASE WHEN "+n+" IS NULL THEN N'0' ELSE N'1'+"+e+" END AS "+n)
 ctes=inner.args.pop('with_',None)
 raw='SELECT TOP ('+str(budget+1)+') '+', '.join(output)+' FROM ('+inner.sql(dialect='tsql',comments=False).rstrip(';')+') AS original_result_relation'
 outer=sqlglot.parse_one(raw,read='tsql')
 if ctes:outer.set('with_',ctes)
 if options:outer.set('options',options)
 from .wide_rows import pack_projection, WIDE_THRESHOLD
 if len(cols)>WIDE_THRESHOLD:outer=pack_projection(outer)
 return outer.sql(dialect='tsql',comments=False)

def count_query(tree):
 inner=tree.copy();ctes=inner.args.pop('with_',None)
 options=_wrapper_options(inner)
 if inner.args.get('order') and not inner.args.get('limit') and not inner.args.get('offset'):inner.set('order',None)
 outer=sqlglot.parse_one('SELECT TOP (1) CONVERT(nvarchar(100), COUNT_BIG(*)) AS exact_query_rows FROM ('+inner.sql(dialect='tsql',comments=False).rstrip(';')+') AS original_query_relation',read='tsql')
 if ctes:outer.set('with_',ctes)
 if options:outer.set('options',options)
 return outer.sql(dialect='tsql',comments=False)

def _convert_tagged_row(r,cols):
 """Validate typed fields after the caller has decoded its own transport."""
 if list(r)!=[c['name'] for c in cols]:raise ValueError('Actual column schema changed')
 vals=[]
 for c in cols:
  tagged=r[c['name']]
  if not isinstance(tagged,str) or not (tagged=='0' or tagged.startswith('1')):raise ValueError('Null tag uncertified')
  v=None if tagged=='0' else tagged[1:];k=c['type']
  if v is not None:
   if not isinstance(v,str):raise ValueError('Server canonical text expected')
   if k=='integer':
    if str(int(v))!=v:raise ValueError('Noncanonical integer')
    v=int(v)
   elif k=='decimal':
    if not decimal.Decimal(v).is_finite():raise ValueError('Invalid decimal')
   elif k=='boolean':
    if v not in ['0','1']:raise ValueError('Invalid bit')
    v=v=='1'
   elif k=='binary':
    if not re.fullmatch(r'(?:[0-9A-F]{2})*',v):raise ValueError('Noncanonical binary hex')
   elif k=='date':datetime.date.fromisoformat(v)
   elif k=='datetime':
    # SQL text serialization retains datetime2(7); Python datetime alone would
    # silently discard a nonzero seventh digit. Use the exact comparator's
    # canonical form, preserving the old short representation only losslessly.
    from .result_equivalence import _cell
    canonical=_cell(v,'datetime')[1]
    v=(canonical if canonical[26]!='0' else
       datetime.datetime.fromisoformat(canonical[:26]+canonical[27:]).isoformat())
  vals.append(v)
 return vals


def convert(rows,cols):
 from .wide_rows import unpack_row, TRANSPORT_COLUMN, WIDE_THRESHOLD
 out=[]
 for r in rows:
  if len(cols)>WIDE_THRESHOLD:
   if list(r)!=[TRANSPORT_COLUMN]:raise ValueError('Actual framed column schema changed')
   r=unpack_row(r[TRANSPORT_COLUMN],cols)
  out.append(_convert_tagged_row(r,cols))
 return {'columns':cols,'rows':out}

def prepare(sql,budget):
 bounded=bounded_select(sql,budget)
 tree=sqlglot.parse_one(sql,read='tsql');bound=tree.args.get('limit')
 return {'sql':sqlglot.parse_one(bounded,read='tsql').sql(dialect='tsql',comments=False),'budget':budget,'sentinel':budget+1,'intrinsic_top':int(bound.expression.this) if bound else None,'original_ast':tree.sql(dialect='tsql',comments=False)}

def certify(plan,returned):
 if type(returned) is not int or returned<0 or returned>plan['sentinel']:raise ValueError('Invalid return count')
 if plan['intrinsic_top'] is not None and returned>plan['intrinsic_top']:raise ValueError('Original TOP violated')
 return {'complete':returned<=plan['budget'],'truncated':returned>plan['budget'],'policy':POLICY,'intrinsic_top':plan['intrinsic_top'],'broker_sentinel':plan['sentinel'],'returned_rows':returned,'basis':'gated exact original SELECT relation below independent broker sentinel' if returned<=plan['budget'] else 'broker sentinel reached'}


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def quote(name):
    return '[' + name.replace(']', ']]') + ']'


def runtime_config(config):
    runtime = read(config['runtime_config']) if config.get('runtime_config') else config.get('runtime', config)
    transport = runtime['transport_config']
    if isinstance(transport, str): transport = read(transport)
    return runtime, transport



def view_runtime_config(config, view_id):
    """Select an administrator-pinned runtime after fixed view verification."""
    overrides=config.get('view_runtime_configs',{})
    ids={view['id'] for view in config['view_contracts']}
    if (not isinstance(overrides,dict) or set(overrides)-ids or
            any(not isinstance(path,str) or not Path(path).is_absolute()
                for path in overrides.values())):
        raise ValueError('View runtime overrides require registered view IDs and absolute file paths')
    if view_id in overrides:
        return runtime_config({'runtime_config':overrides[view_id]})
    return runtime_config(config)


def make_transport(runtime, transport_config, catalog):
    kind=runtime.get('transport_kind','registered_finereport')
    if kind=='registered_finereport':
        factory=RegisteredFineReportReadonlyTransport
    elif kind=='registered_native_odbc':
        from report_agent.connectors.registered_native import RegisteredNativeReadonlyTransport
        factory=RegisteredNativeReadonlyTransport
    else:
        raise ValueError('Unknown registered transport kind')
    routes=runtime.get('remote_resource_routes')
    return factory(transport_config,catalog=catalog,**({'remote_routes':routes} if routes else {}))


def resolve_links(tree, runtime):
    tree = tree.copy()
    resolutions = runtime.get('linked_namespace_resolutions', [])
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Dot): continue
        # sqlglot represents four-part names as catalog, db, Dot(schema,table).
        server, database = table.catalog, table.db
        schema, name = table.this.this.name, table.this.expression.name
        matches = [r for r in resolutions if r.get('server','').casefold()==server.casefold()
                   and r.get('database','').casefold()==database.casefold()]
        if len(matches)!=1: raise ValueError('Linked namespace lacks unique independent approval')
        r=matches[0]
        if r.get('verified') is not True or sha(r['proof_file'])!=r['proof_sha256']:
            raise ValueError('Linked namespace proof is missing or changed')
        proof=read(r['proof_file'])
        if proof.get('verified') is not True or proof.get('server')!=r['server'] or proof.get('database')!=r['database'] or proof.get('resolved_database')!=r['resolved_database']:
            raise ValueError('Linked namespace proof identity mismatch')
        if schema.casefold()!='dbo':raise ValueError('Only verified dbo linked resources supported')
        table.set('this',exp.to_identifier(name));table.set('db',exp.to_identifier(schema))
        table.set('catalog',exp.to_identifier(r['resolved_database']))
    return tree


from report_agent.execution.projection import expand_simple_stars
from report_agent.execution.recursive_cte import normalize_tsql_recursive_ctes


def output_contract(tree, resources, default_database, catalog, budget):
    gate=validate_registered_read_only_sql(tree.copy().limit(budget+1).sql(dialect='tsql'),budget+1,catalog,default_database=default_database)
    metadata=[]
    for resource in resources:
        key=tuple(resource[k].casefold() for k in ('database','schema','table'))
        name='__registered_'+hashlib.sha256('\0'.join(key).encode()).hexdigest()
        metadata.extend({'TABLE_NAME':name,'COLUMN_NAME':c['name'],'DATA_TYPE':c['type'],'TABLE_SCHEMA':'dbo'} for c in resource['columns'])
    return infer_output_types(gate.validation_sql,metadata),gate


def reference_query_fingerprints(raw_query, resource):
    """Verify one explicitly selected audit convention, never guess or retry."""
    policy = resource.get('query_hash_normalization', 'exact')
    if policy not in {'exact', 'strip_outer_whitespace'}:
        raise ValueError('Unknown reference query hash normalization policy')
    audit_text = raw_query if policy == 'exact' else raw_query.strip()
    raw_digest = hashlib.sha256(raw_query.encode()).hexdigest()
    audit_digest = hashlib.sha256(audit_text.encode()).hexdigest()
    if audit_digest != resource['query_sha256']:
        raise ValueError('Reference query differs from frozen audited dataset')
    return {'raw_query_sha256': raw_digest, 'audit_query_sha256': audit_digest,
            'query_hash_normalization': policy}


def measure_native_context(transport,runtime,transport_config):
    """Measure the same authenticated session used for the actual candidate.

    Closed metadata SELECTs do not extend any business-query grants. These
    observations establish measured session context, never historical FR
    equivalence or transactionally atomic company data.
    """
    if runtime.get('transport_kind')!='registered_native_odbc':
        raise ValueError('Measured native comparison requires registered native transport')
    from report_agent.connectors.source_context import probe_source_context, probe_source_session_options
    database=transport_config['database'];address=runtime['expected_address']
    return {'source_context':probe_source_context(transport,database=database,expected_address=address),
            'source_options':probe_source_session_options(transport,database=database,expected_address=address)}


def execute_candidate_field_absence(request,config,spec):
    """Prove missing required output names across the entire frozen candidate.

    No SQL result is fabricated. All original query interfaces pass the ordinary
    namespace/column/function gates, independently of any guessed dataset match.
    """
    from .view_scope import candidate_field_absence_scope
    runtime,_=view_runtime_config(config,spec['id'])
    resources=runtime['registry_resources'];catalog=RegisteredNamespaceCatalog(resources)
    def resolve(query,connection,dataset,role='candidate'):
        default=runtime['dataset_connections'][role].get(connection)
        if not default:raise ValueError('Original named connection has no verified database mapping')
        bound=bind_compiled_parameters(query,request['context']['parameters'])
        # Match ordinary execute: comments leave only the disposable parsed
        # validation copy. Original CPT/query text and fingerprint stay intact.
        parsed=sqlglot.parse_one(bound,read='tsql')
        tree=resolve_links(sqlglot.parse_one(parsed.sql(dialect='tsql',comments=False),read='tsql'),runtime)
        tree=normalize_tsql_recursive_ctes(expand_simple_stars(tree,resources,default))
        return output_contract(tree,resources,default,catalog,request['max_rows'])[0]
    ref=Path(request['reference_cpt']);raw=ref.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=config['reference_cpt_sha256']:
        raise ValueError('Missing field scope reference fingerprint mismatch')
    nodes=parse_finereport_xml(raw).findall('./TableDataMap/TableData')
    matches=[n for n in nodes if n.get('name')==spec['reference_dataset']]
    if len(matches)!=1:raise ValueError('Unique authored reference dataset required')
    node=matches[0];query=node.findtext('Query','')
    reference_query_fingerprints(query,config['resources'][spec['id']])
    columns=resolve(query,node.findtext('./Connection/DatabaseName','').strip(),spec['reference_dataset'],'reference')
    evidence=candidate_field_absence_scope(spec,reference_cpt=ref,
        reference_sha256=config['reference_cpt_sha256'],candidate_cpt=request['cpt'],
        candidate_sha256=request['cpt_sha256'],reference_columns=columns,resolve_columns=resolve)
    return {'cpt_sha256':request['cpt_sha256'],'context':request['context'],
        'complete':True,'truncated':False,'views':{},'artifact_role':'candidate',
        'scope_absence_certification':evidence,'query_executed':False,'scripts_executed':False}


def execute(request,config):
    role=request['artifact_role']
    if role not in {'reference','reference_after','candidate'}:raise ValueError('Unknown artifact role')
    if len(request['views'])!=1:raise ValueError('One logical view per broker request required')
    spec=request['views'][0]
    contracts=[v for v in config['view_contracts'] if v['id']==spec['id']]
    if len(contracts)!=1 or any(spec.get(k)!=contracts[0].get(k) for k in ('reference_dataset','candidate_dataset','blocked','blocked_reason','ordered')):
        raise ValueError('Requested view differs from fixed view contract')
    spec=contracts[0]
    if spec.get('blocked'):raise ValueError('Reference view explicitly blocked: '+str(spec.get('blocked_reason')))
    if role=='candidate' and spec.get('reference_scope')=='missing_reference_fields':
        return execute_candidate_field_absence(request,config,spec)
    complete_record=config.get('resources',{}).get(spec['id'],{}).get('complete_result')
    if complete_record is not None and (
            not isinstance(complete_record,dict) or set(complete_record)!={'policy','max_pages'} or
            complete_record.get('policy')!='exact-typed-relation-keyset-pages-v1' or
            type(complete_record.get('max_pages')) is not int or not 1<=complete_record['max_pages']<=10000):
        raise ValueError('Explicit finite complete-relation transport policy required')
    dataset=spec.get('candidate_dataset' if role=='candidate' else 'reference_dataset')
    if not dataset:raise ValueError('Explicit role dataset mapping missing')
    path=Path(request['cpt']);raw=path.read_bytes()
    if len(raw)>16*1024*1024:raise ValueError('CPT byte budget exceeded')
    digest=hashlib.sha256(raw).hexdigest()
    if digest!=request['cpt_sha256']:raise ValueError('Request CPT fingerprint mismatch')
    if role!='candidate' and digest!=config['reference_cpt_sha256']:raise ValueError('Reference is not fixed allowlisted CPT')
    root=parse_finereport_xml(raw)
    nodes=root.findall('./TableDataMap/TableData');datasets={n.get('name'):n for n in nodes}
    if len(datasets)!=len(nodes) or dataset not in datasets:raise ValueError('Missing or duplicate named dataset')
    node=datasets[dataset]
    runtime,transport_config=view_runtime_config(config,spec['id'])
    resources=runtime['registry_resources'];catalog=RegisteredNamespaceCatalog(resources)
    connection=node.findtext('./Connection/DatabaseName','').strip()
    connection_role='candidate' if role=='candidate' else 'reference'
    default_database=runtime['dataset_connections'][connection_role].get(connection)
    if not default_database:raise ValueError('Original named connection has no verified database mapping')
    raw_query=node.findtext('Query','')
    native_record=config['resources'][spec['id']].get('reference_scratch',{})
    measured_native=native_record.get('policy')=='native_bound_batch_measured'
    anchored=measured_native or config.get('measured_execution_policy')=='shared_evaluator_anchor'
    measured_clock=request.get('context',{}).get('measured_execution') if anchored else None
    if anchored and not isinstance(measured_clock,dict):
        raise ValueError('Explicit shared measured native evaluation context required')
    query_fingerprints = {'raw_query_sha256': hashlib.sha256(raw_query.encode()).hexdigest(),
                          'audit_query_sha256': None, 'query_hash_normalization': None}
    if role!='candidate':
        query_fingerprints = reference_query_fingerprints(raw_query, config['resources'][spec['id']])
    scratch_record=config['resources'][spec['id']].get('reference_scratch') if role!='candidate' else None
    if scratch_record is not None:
        if config['resources'][spec['id']].get('reference_procedure') is not None:
            raise ValueError('One explicit reference execution adapter required')
        from .scratch_reference import execute_scratch_reference
        receipt=execute_scratch_reference(scratch_record,request,dataset=dataset,raw_query=raw_query)
        receipt['execution_provenance'][spec['id']].update(query_fingerprints,
            configured_company_endpoint=runtime.get('expected_address'))
        return receipt
    procedure_expansion=None
    procedure_record=config['resources'][spec['id']].get('reference_procedure') if role!='candidate' else None
    if procedure_record is not None:
        from .readonly_procedure import expand_captured_reference_procedure
        procedure_expansion=expand_captured_reference_procedure(procedure_record,
            bind_scalars(raw_query,request['context']['parameters']),
            execution_database=transport_config.get('database'))
        bound=procedure_expansion['sql']
        default_database=procedure_expansion['module_database']
    else:
        bound=bind_compiled_parameters(raw_query,request['context']['parameters'])
    if anchored:
        from .native_batch_compile import apply_measured_clock
        bound=apply_measured_clock(bound,measured_clock)
    # Remove comments only on the parsed AST copy; executable nodes remain.
    parsed=sqlglot.parse_one(bound,read='tsql')
    tree=resolve_links(sqlglot.parse_one(parsed.sql(dialect='tsql',comments=False),read='tsql'),runtime)
    tree=normalize_tsql_recursive_ctes(expand_simple_stars(tree,resources,default_database))
    budget=request['max_rows']
    if type(budget)is not int or not 1<=budget<=5000:raise ValueError('Invalid complete-result row budget')
    plan=prepare(tree.sql(dialect='tsql'),budget)
    columns,gate=output_contract(tree,resources,default_database,catalog,budget)
    from .resource_route_policy import require_resource_routes
    require_resource_routes(runtime,catalog,gate.resource_names)
    from .query_closure_budget import audit_query_closure_budget
    query_budget=audit_query_closure_budget(resources,gate.resource_names,runtime.get('query_closure_budget'))
    # Fully qualify original physical sources using the original named connection
    # before executing through the different registered service default.
    from sqlglot.optimizer.scope import traverse_scope
    for scope in traverse_scope(tree):
        for source in scope.sources.values():
            if isinstance(source,exp.Table) and isinstance(source.this,exp.Identifier) and not source.catalog:
                source.set('catalog',exp.to_identifier(default_database));source.set('db',exp.to_identifier(source.db or 'dbo'))
    if spec.get('ordered'):raise ValueError('Ordered evaluation wrapper is not certified')
    typed=serialize_query(tree,columns,budget)
    count_sql=count_query(tree)
    from .reference_preconditions import prepare_reference_preconditions, measure_reference_preconditions
    def compile_precondition(query):
        guard_bound=bind_compiled_parameters(query,request['context']['parameters'])
        guard_parsed=sqlglot.parse_one(guard_bound,read='tsql')
        guard_tree=resolve_links(sqlglot.parse_one(guard_parsed.sql(dialect='tsql',comments=False),read='tsql'),runtime)
        reference_defaults=set(runtime['dataset_connections'].get('reference',{}).values())
        guard_default=next(iter(reference_defaults)) if len(reference_defaults)==1 else default_database
        if len(reference_defaults)!=1 and any(isinstance(source,exp.Table) and not source.catalog
                for scope in traverse_scope(guard_tree) for source in scope.sources.values()):
            raise ValueError('Unqualified reference preconditions require an unambiguous reference database')
        guard_tree=normalize_tsql_recursive_ctes(expand_simple_stars(guard_tree,resources,guard_default))
        prepare(guard_tree.sql(dialect='tsql'),2)
        guard_columns,guard_gate=output_contract(guard_tree,resources,guard_default,catalog,2)
        if guard_columns != [{'name':'violations','type':'integer'}]:
            raise ValueError('Reference precondition requires one integer violations column')
        require_resource_routes(runtime,catalog,guard_gate.resource_names)
        audit_query_closure_budget(resources,guard_gate.resource_names,runtime.get('query_closure_budget'))
        for guard_scope in traverse_scope(guard_tree):
            for source in guard_scope.sources.values():
                if isinstance(source,exp.Table) and isinstance(source.this,exp.Identifier) and not source.catalog:
                    source.set('catalog',exp.to_identifier(guard_default));source.set('db',exp.to_identifier(source.db or 'dbo'))
        return {'typed_query':serialize_query(guard_tree,guard_columns,2),'columns':guard_columns,
            'bound_query_sha256':hashlib.sha256(guard_bound.encode()).hexdigest()}
    preconditions=prepare_reference_preconditions(
        config['resources'][spec['id']].get('reference_preconditions'),compile_precondition)
    routes=runtime.get('remote_resource_routes')
    transport=make_transport(runtime,transport_config,catalog)
    try:
        measured_started=datetime.datetime.now(datetime.timezone.utc).isoformat()
        identity=transport.preflight()
        if not runtime.get('expected_address'):raise ValueError('Independent physical endpoint address required')
        address=transport.fetch("SELECT TOP (1) CONVERT(nvarchar(128), CONNECTIONPROPERTY('local_net_address')) AS local_net_address",1)
        if address!=[{'local_net_address':runtime['expected_address']}]:raise ValueError('Physical target changed')
        measured_before=None
        if measured_native:
            measured_before=measure_native_context(transport,runtime,transport_config)
        def fetch_precondition(plan):
            return convert(transport.fetch(plan['typed_query'],3),plan['columns'])
        preconditions_before=measure_reference_preconditions(preconditions,fetch_precondition,phase='before')
        rows=transport.fetch(typed,budget+1) if complete_record is None else None
        actual_typed=transport.execution_sql(typed) if routes else typed
        counts=transport.fetch(count_sql,1)
        actual_count=transport.execution_sql(count_sql) if routes else count_sql
        if (len(counts)!=1 or set(counts[0])!={'exact_query_rows'} or not isinstance(counts[0]['exact_query_rows'],str)
                or not re.fullmatch(r'\d+',counts[0]['exact_query_rows'])):raise ValueError('Invalid independent count receipt')
        total=int(counts[0]['exact_query_rows'])
        complete_table=None;page_queries=[]
        if complete_record is not None:
            from .complete_relation import collect_complete_relation
            complete_table=collect_complete_relation(tree,columns,transport.fetch,
                page_rows=budget,max_pages=complete_record['max_pages'],expected_total=total)
            page_queries=complete_table.pop('page_queries')
            proof=complete_table['complete_relation'];complete=True
        else:
            proof=certify(plan,len(rows))
            complete=proof['complete'] and total==len(rows) and total<=budget
            if proof['complete'] and total!=len(rows):raise ValueError('Independent original relation count mismatch')
        preconditions_after=measure_reference_preconditions(preconditions,fetch_precondition,phase='after')
        if sha(path)!=digest:raise ValueError('CPT changed during execution')
        if procedure_expansion is not None and sha(procedure_expansion['capture_file'])!=procedure_expansion['capture_sha256']:
            raise ValueError('Module capture changed during execution')
        measured_evidence={}
        if measured_native:
            measured_after=measure_native_context(transport,runtime,transport_config)
            measured_evidence={'measured_native_context':{
                'policy':'native_bound_batch_measured','clock_context':measured_clock,
                'before':measured_before,'after':measured_after,
                'started_at':measured_started,
                'finished_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),
                'cpt_sha256':digest,'raw_query_sha256':hashlib.sha256(raw_query.encode()).hexdigest(),
                'bound_query_sha256':hashlib.sha256(bound.encode()).hexdigest(),
                'company_database_modified':False}}
        return {'cpt_sha256':digest,'context':request['context'],'complete':complete,'truncated':not complete,
                **measured_evidence,
                'views':{spec['id']:complete_table if complete_table is not None else convert(rows,columns)},'identity':identity,'scripts_executed':False,
                'completeness_proof':{**proof,'exact_original_relation_count':total},
                'adapter_policy':POLICY,'serialization_policy':('sql-server-exact-tagged-utf16-framed-row-v3'
                    if len(columns)>80 else 'sql-server-exact-text-with-null-tag-v2'),
                'transport':('registered_native_odbc' if runtime.get('transport_kind')=='registered_native_odbc'
                             else 'normal_authenticated_finereport_preview'),
                'execution_provenance':{spec['id']:{'dataset':dataset,'role':role,'decoded_query_sha256':hashlib.sha256(raw_query.encode()).hexdigest(),
                    **query_fingerprints,
                    'reference_preconditions':{'before':preconditions_before,'after':preconditions_after,
                        'scope':'observed invariants only; not transactional coherence or business approval'},
                    **({'reference_procedure_expansion':{k:v for k,v in procedure_expansion.items() if k!='sql'}} if procedure_expansion is not None else {}),
                    'bound_query':bound,'executed_query':actual_typed,'count_query':actual_count,'total_count':total,
                    'logical_serialization_query':typed,
                    **({'complete_relation_page_queries':page_queries,
                        'complete_relation_executed_page_queries':[transport.execution_sql(q) if routes else q for q in page_queries],
                        'complete_relation_business_query_unchanged':True} if complete_record is not None else {}),
                    'remote_route_provenance':transport.remote_routes.provenance if routes else [],
                    'parameter_binding_policy': 'captured-static-positional-select-procedure' if procedure_expansion is not None else 'exact-compiler-declarations' if '${SUBSTITUTE(' in raw_query else 'bounded-static-scalar-ast',
                    'parameter_transformation': 'Explicit scalar values substituted as literals; declaration assignment CAST preserves SQL length and precision; no prefix statements executed',
                    'executed_query_sha256':hashlib.sha256(actual_typed.encode()).hexdigest(),
                    'broker_sha256':sha(__file__),'resource_names':gate.resource_names,'query_closure_budget':query_budget,
                    'collected_at':datetime.datetime.now(datetime.timezone.utc).isoformat()}}}
    finally:transport.close()


_FRAMEWORK_REASONS = {
    'unverified_connection_mapping': ('Original named connection has no verified database mapping',),
    'unmapped_view': ('Explicit role dataset mapping missing', 'Missing or duplicate named dataset',
                     'Requested view differs from fixed view contract'),
    'unsafe_reference_program': ('Static single SELECT required', 'Static prefix must end with exactly one SELECT',
                                 'Read-only SELECT required', 'Unsupported statement in static prefix',
                                 'mutating or administrative SQL is forbidden', 'stacked statements are forbidden'),
    'unsupported_static_parameters': ('Missing explicit parameter', 'Explicit string scalar required',
        'Unsupported FineReport expression', 'Unsupported declaration or dynamic SQL',
        'Unsupported declaration value', 'Compiler declaration binding mismatch', 'Unbound SQL variable',
        'Static scalar declaration type required', 'Unsupported MAX scalar type',
        'Invalid scalar declaration length', 'Invalid scalar numeric precision',
        'Unsupported static declaration type', 'Unsupported static scalar batch syntax',
        'Only static literal scalar assignments supported', 'Undeclared or reassigned scalar variable',
        'Only scalar variables may be declared', 'Duplicate or excessive scalar declarations',
        'Unsupported SET statement', 'Only scalar SET and SET NOCOUNT ON supported',
        'Unused scalar declarations cannot be silently removed'),
    'reference_fingerprint_mismatch': ('Reference query differs from frozen audited dataset',
                                       'Reference is not fixed allowlisted CPT'),
    'artifact_fingerprint_mismatch': ('Request CPT fingerprint mismatch', 'CPT changed during execution'),
    'target_identity_mismatch': ('Physical target changed', 'Independent physical endpoint address required',
        'FineReport connected database does not match the configured target'),
}


def framework_failure_category(error):
    """Classify only known framework messages; never infer a SQL/permission cause."""
    from .reference_preconditions import ReferencePreconditionFailed
    if isinstance(error,ReferencePreconditionFailed):return 'reference_contract_precondition_failed'
    from .resource_route_policy import ResourceRoutePolicyError
    if type(error) is ResourceRoutePolicyError:
        return error.category
    if not isinstance(error, ValueError):
        return 'broker_execution_failed'
    message = str(error)
    for category, reasons in _FRAMEWORK_REASONS.items():
        if message in reasons:
            return category
    # These two diagnostics carry a variable identifier after a fixed delimiter.
    if message.startswith('physical resource is not registered: '):
        return 'unregistered_physical_resource'
    if message.startswith('unregistered SQL function: '):
        return 'unsupported_sql_function'
    return 'broker_validation_failed'


def blocked_receipt(request, error):
    """Bind unavailable evidence to its request without inventing a cause.

    Receipts are private evaluator artifacts. Only the explicit upstream
    diagnostic fields cross this boundary; arbitrary exception attributes do not.
    """
    request = request if isinstance(request, dict) else {}
    upstream = getattr(error, 'diagnostic', None)
    diagnostic = {'category': framework_failure_category(error), 'upstream_code': None}
    if isinstance(upstream, dict):
        if isinstance(upstream.get('category'), str):
            diagnostic['category'] = upstream['category']
        code = upstream.get('upstream_code')
        if code is None or isinstance(code, (str, int)):
            diagnostic['upstream_code'] = code
        if isinstance(upstream.get('server_message'), str):
            diagnostic['server_message'] = upstream['server_message']
    from .scratch_reference import ScratchReferenceUnavailable
    scratch_evidence={'scratch_reference_replay':error.evidence} if isinstance(error,ScratchReferenceUnavailable) else {}
    from .reference_preconditions import ReferencePreconditionFailed
    condition_evidence={'reference_precondition_failure':error.evidence} if isinstance(error,ReferencePreconditionFailed) else {}
    return {'schema_version': 1, 'state': 'blocked', 'complete': False,
            'cpt_sha256': request.get('cpt_sha256'),
            'artifact_role': request.get('artifact_role'),
            'context': request.get('context'),
            'error_type': type(error).__name__, 'reason': str(error),
            'diagnostic': diagnostic, **scratch_evidence, **condition_evidence}


def main():
    p=argparse.ArgumentParser();p.add_argument('--config',required=True);p.add_argument('--request',required=True);p.add_argument('--output',required=True);a=p.parse_args()
    request = None
    try:
        request = read(a.request)
        result = execute(request, read(a.config))
        result['artifact_role'] = request['artifact_role']
        code = 0
    except Exception as e:
        result = blocked_receipt(request, e)
        code = 1
    Path(a.output).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    return code

if __name__=='__main__':raise SystemExit(main())
