"""Narrow relational proof, independent of floating SUM execution order."""
import hashlib
import re
from sqlglot import exp, parse_one


def apply_source_parameter_usage(source: dict, contract: dict) -> dict:
    """Analyze a supported CPT list macro, never evaluate arbitrary expressions."""
    if contract.get('original_sql_sha256')!=source['source_sql_sha256']:
        raise ValueError('parameter usage source fingerprint does not match')
    from report_agent.orchestration.codex_factory import _without_sql_comments
    sql=_without_sql_comments(source['source_sql'])
    macro='${if(len(cinvtype) == 0,\'\'," and cinvtype in (\'"+cinvtype+"\') ")}'
    sql=sql.replace(macro,' AND cinvtype IN (@cinvtype)')
    sql=re.sub(r"'\$\{([A-Za-z_][A-Za-z0-9_]*)\}'",r'@\1',sql)
    sql=re.sub(r'\$\{([A-Za-z_][A-Za-z0-9_]*)\}',r'@\1',sql)
    if '${' in sql:raise ValueError('unsupported source parameter expression')
    proof=source_parameter_liveness(sql,source['source_parameters'],contract['unused_output'])
    return {**source,'source_parameters':proof['active_parameters'],
            'source_declared_parameters':list(source['source_parameters']),
            'source_parameter_usage_proof':{k:v for k,v in proof.items() if k!='source_sql'}}


def source_parameter_liveness(sql: str, declared_parameters, unused_output: str) -> dict:
    """Annotate dependency liveness without rewriting any source execution SQL.

    This proof concerns aggregate input multiplicity, not the numerical execution
    order of floating sums or approval of migration business correspondence.
    """
    declared=[str(p).casefold() for p in declared_parameters]
    before={p.name.casefold() for p in parse_one(sql,read='tsql').find_all(exp.Parameter)}
    if len(declared)!=len(set(declared)) or set(declared)!=before:
        raise ValueError('declared parameters do not exactly match rendered source')
    proof=prove_unused_grouped_left_join(sql,unused_output)
    inactive=set(proof['removed_parameters'])
    return {'source_sql':sql,'active_parameters':[p for p in declared if p not in inactive],
            'inactive_parameters':[p for p in declared if p in inactive],
            'execution_sql_rewritten':False,'dependency_proof':proof}


def prove_unused_grouped_left_join(sql: str, unused_output: str) -> dict:
    tree=parse_one(sql,read='tsql')
    joins=list(tree.find_all(exp.Join))
    if len(joins)!=1:raise ValueError('requires exactly one join')
    join=joins[0];inner=join.parent;right=join.this
    if (join.side!='LEFT' or not isinstance(inner,exp.Select)
            or not isinstance(right,exp.Subquery) or not isinstance(right.this,exp.Select)):
        raise ValueError('requires grouped LEFT JOIN')
    group=right.this.args.get('group')
    if (group is None or len(group.expressions)!=1 or not isinstance(group.expressions[0],exp.Column)
            or any(group.args.get(k) for k in ('grouping_sets','cube','rollup'))):
        raise ValueError('right side must group by one column')
    condition=join.args.get('on')
    if not isinstance(condition,exp.EQ) or not all(isinstance(c,exp.Column) for c in (condition.this,condition.expression)):
        raise ValueError('requires column equality')
    alias=right.alias_or_name.casefold()
    columns=[condition.this,condition.expression]
    matches=[c for c in columns if c.table.casefold()==alias]
    if len(matches)!=1 or matches[0].name.casefold()!=group.expressions[0].name.casefold():
        raise ValueError('join must use the unique group key')
    keys=[e for e in right.this.expressions if e.alias_or_name.casefold()==matches[0].name.casefold()]
    if len(keys)!=1:raise ValueError('ambiguous right group key output')
    key=keys[0].this if isinstance(keys[0],exp.Alias) else keys[0]
    if not isinstance(key,exp.Column) or key.name.casefold()!=group.expressions[0].name.casefold():
        raise ValueError('right group key must be projected unchanged')
    left=inner.args.get('from_')
    if left is None or not isinstance(left.this,exp.Table):raise ValueError('requires single physical left table')
    left_alias=left.this.alias_or_name.casefold()
    if not any(c.table.casefold()==left_alias for c in columns):raise ValueError('invalid left key')
    projections=inner.expressions
    if (len(projections)!=2 or not projections[0].is_star
            or projections[0].table.casefold()!=left_alias
            or projections[1].alias_or_name.casefold()!=unused_output.casefold()):
        raise ValueError('requires left star and one unused output')
    for key in ('group','having','qualify','order','limit','distinct'):
        if inner.args.get(key):raise ValueError('unsupported inner clause')
    where=inner.args.get('where')
    right_names={e.alias_or_name.casefold() for e in right.this.expressions}
    if where is not None and any(c.table.casefold()!=left_alias and
            (c.table or c.name.casefold() in right_names) for c in where.find_all(exp.Column)):
        raise ValueError('inner filter can only use the left source')
    outer=inner.parent
    while outer is not None and not isinstance(outer,exp.Select):outer=outer.parent
    if outer is None:raise ValueError('missing outer aggregate')
    relevant=[*outer.expressions,*[outer.args[k] for k in ('where','group','having','order') if outer.args.get(k)]]
    if any(e.is_star or any(c.name.casefold()==unused_output.casefold() for c in e.find_all(exp.Column)) for e in relevant):
        raise ValueError('outer query uses the removed output')
    if not any(e.find(exp.AggFunc) for e in outer.expressions):raise ValueError('requires explicit aggregate outputs')
    before={p.name.casefold() for p in tree.find_all(exp.Parameter)}
    inner.set('joins',[]);inner.set('expressions',[projections[0]])
    after={p.name.casefold() for p in tree.find_all(exp.Parameter)}
    return {'proof_kind':'aggregate_input_multiset_preserved',
            'source_sha256':hashlib.sha256(sql.encode()).hexdigest(),
            'normalized_sql':tree.sql(dialect='tsql'),
            'removed_parameters':sorted(before-after),
            'bitwise_float_equivalence_proven':False}
