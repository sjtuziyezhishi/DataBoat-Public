"""Evaluator-only discovery of candidate parameter tuples, never answer scoring.

Supports a deliberately closed equality/conjunction shape. The returned probe
must pass registered read-only authorization and verified routing before use.
Discovered tuples must be tested with the original unmodified scoring query.
Neither this plan nor reference SQL belongs in generation model input.
"""
import hashlib
import re
import copy
from pathlib import Path
import sqlglot
from sqlglot import exp
from .registered_broker import bind_compiled_parameters


def build_parameter_domain_query(sql,parameter_names,*,max_rows=20):
    if not isinstance(sql,str) or len(sql.encode())>256*1024:raise ValueError('Bounded source query required')
    if (not isinstance(parameter_names,list) or not 1<=len(parameter_names)<=32
            or any(not isinstance(n,str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,79}',n) for n in parameter_names)
            or len({n.casefold() for n in parameter_names})!=len(parameter_names)):
        raise ValueError('Unique explicit parameter names required')
    if type(max_rows) is not int or not 1<=max_rows<=50:raise ValueError('Finite parameter discovery budget required')
    digest=hashlib.sha256(sql.encode()).hexdigest()
    prefix='__SCENARIO_'+digest[:20]+'_'
    if prefix in sql:raise ValueError('Parameter marker collision')
    markers={name:prefix+name for name in parameter_names}
    tree=sqlglot.parse_one(bind_compiled_parameters(sql,markers),read='tsql')
    if not isinstance(tree,exp.Select) or any(isinstance(n,(exp.Window,exp.Into)) for n in tree.walk()):
        raise ValueError('Unsupported parameter domain relation')
    outer_with=tree.args.get('with_');ctes={}
    if len(list(tree.find_all(exp.With)))!=int(outer_with is not None) or outer_with and outer_with.args.get('recursive'):
        raise ValueError('Nested/recursive CTE discovery is unsupported')
    for cte in outer_with.expressions if outer_with is not None else []:
        key=cte.alias.casefold()
        if key in ctes or not isinstance(cte.this,exp.Select):raise ValueError('Unique read-only CTEs required')
        ctes[key]=cte
    replacements=[];columns={};where=None
    for name,marker in markers.items():
        occurrences=[n for n in tree.walk() if isinstance(n,(exp.Literal,exp.National)) and n.this==marker]
        if len(occurrences)!=1:raise ValueError('Parameter must have exactly one certified filter occurrence')
        literal=occurrences[0];expression=literal
        while isinstance(expression.parent,(exp.Trim,exp.Lower,exp.Upper,exp.Paren)):
            expression=expression.parent
        equality=expression.parent
        if not isinstance(equality,exp.EQ):raise ValueError('Only direct or trim/case-normalized equality parameters supported')
        other=equality.expression if equality.this is expression else equality.this
        if not isinstance(other,exp.Column):raise ValueError('Parameter equality requires an explicit source column')
        parent=equality.parent
        while isinstance(parent,(exp.And,exp.Paren)):parent=parent.parent
        if not isinstance(parent,exp.Where) or where is not None and parent is not where:
            raise ValueError('Only a common WHERE conjunction parameter scope supported')
        where=parent
        columns[name]=other.copy();replacements.append((literal,other.copy()))
    for literal,column in replacements:literal.replace(column)
    selection=where.parent
    if (not isinstance(selection,exp.Select) or
            selection is not tree and not (isinstance(selection.parent,exp.CTE) and selection.parent.parent is outer_with) or
            any(selection.args.get(k) for k in ('distinct','group','having','offset','qualify'))):
        raise ValueError('Unsupported parameter selection scope')
    tree=selection.copy();tree.set('with_',None)
    needed=set()
    def dependencies(query,stack):
        for table in query.find_all(exp.Table):
            key=table.name.casefold()
            if table.catalog or table.db or key not in ctes:continue
            if key in stack:raise ValueError('Recursive CTE dependency')
            if key in needed:continue
            dependencies(ctes[key].this,stack|{key});needed.add(key)
    dependencies(tree,set())
    if needed:tree.set('with_',exp.With(expressions=[cte.copy() for key,cte in ctes.items() if key in needed]))
    # Retain every WHERE condition. Replacing each parameter with its own source
    # column keeps trim/case fixed-point checks and excludes NULL equality keys.
    # Only this discovery projection/ordering/budget changes; source_sql stays fixed.
    tree.set('expressions',[exp.alias_(exp.Cast(this=columns[name].copy(),to=exp.DataType.build('nvarchar(max)',dialect='tsql')),name,quoted=True) for name in parameter_names])
    tree.set('distinct',exp.Distinct());tree.set('limit',exp.Limit(expression=exp.Literal.number(max_rows)))
    # SQL Server aliases cannot be referenced inside a NULL-order emulation CASE.
    # Choose native ASC NULLS FIRST so the renderer orders by aliases directly.
    tree.set('order',exp.Order(expressions=[exp.Ordered(this=exp.column(name,quoted=True),desc=False,nulls_first=True) for name in parameter_names]))
    return {'purpose':'parameter_discovery_only_not_scoring','source_sql':sql,'source_sql_sha256':digest,
        'sql':tree.sql(dialect='tsql',comments=False),'parameter_names':list(parameter_names),'max_rows':max_rows,
        'parameter_scope':'root' if selection.parent is None else 'cte','dependency_cte_count':len(needed),
        'requires_registered_readonly_gate':True,'requires_original_query_nonempty_validation':True,
        'sql_executed':False,'business_correctness_verified':False}


def discover_parameter_scenarios(request,config,*,max_candidates=20,max_trials=3):
    """Private evaluator operation; validate selected tuples against frozen CPT.

    An ordinary original-query run first verifies the full reference contract.
    The probe uses the same registered transport, endpoint check and routes.
    This returns no score and never edits candidate SQL or the scoring request.
    """
    from . import registered_broker as broker
    from sqlglot.optimizer.scope import traverse_scope
    if request.get('artifact_role')!='reference':raise ValueError('Reference-only parameter discovery')
    if type(max_trials) is not int or not 1<=max_trials<=10:raise ValueError('Finite original-query trial budget required')
    baseline=broker.execute(request,config)
    path=Path(request['cpt']);raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=request['cpt_sha256']:raise ValueError('CPT changed during discovery')
    spec=request['views'][0]
    node=next(n for n in broker.parse_finereport_xml(raw).findall('./TableDataMap/TableData') if n.get('name')==spec['reference_dataset'])
    plan=build_parameter_domain_query(node.findtext('Query',''),list(request['context']['parameters']),max_rows=max_candidates)
    runtime,transport_config=broker.view_runtime_config(config,spec['id'])
    default=runtime['dataset_connections']['reference'][node.findtext('./Connection/DatabaseName','').strip()]
    tree=broker.resolve_links(sqlglot.parse_one(plan['sql'],read='tsql'),runtime)
    tree=broker.expand_simple_stars(tree,runtime['registry_resources'],default)
    for scope in traverse_scope(tree):
        for source in scope.sources.values():
            if isinstance(source,exp.Table) and isinstance(source.this,exp.Identifier) and not source.catalog:
                source.set('catalog',exp.to_identifier(default));source.set('db',exp.to_identifier(source.db or 'dbo'))
    transport=broker.make_transport(runtime,transport_config,broker.RegisteredNamespaceCatalog(runtime['registry_resources']))
    try:
        transport.preflight()
        if not runtime.get('expected_address'):raise ValueError('Independent physical endpoint address required')
        actual=transport.fetch("SELECT TOP (1) CONVERT(nvarchar(128), CONNECTIONPROPERTY('local_net_address')) AS local_net_address",1)
        if actual!=[{'local_net_address':runtime['expected_address']}]:raise ValueError('Physical target changed')
        tuples=transport.fetch(tree.sql(dialect='tsql',comments=False),max_candidates)
    finally:transport.close()
    plan['sql_executed']=True
    plan['registered_logical_probe_sql']=tree.sql(dialect='tsql',comments=False)
    trials=[];selected=None
    for parameters in tuples[:max_trials]:
        if set(parameters)!=set(request['context']['parameters']) or any(not isinstance(v,str) for v in parameters.values()):
            raise ValueError('Invalid discovered parameter tuple')
        trial=copy.deepcopy(request);trial['context']['parameters']=parameters.copy()
        try:
            receipt=broker.execute(trial,config)
            nonempty=receipt.get('complete') is True and any(v['rows'] for v in receipt['views'].values())
            trials.append({'request':trial,'receipt':receipt,'complete_nonempty':nonempty})
            if nonempty:selected=trial;break
        except Exception as error:
            trials.append({'request':trial,'failure':broker.blocked_receipt(trial,error),'complete_nonempty':False})
    return {'state':'selected' if selected else 'no_validated_nonempty_scenario','plan':plan,
            'baseline_receipt':baseline,'tuples':tuples,'trials':trials,'selected_request':selected,
            'scoring_sql_changed':False,'score':None,'gold_material_for_generation':False,
            'database_modified':False}
