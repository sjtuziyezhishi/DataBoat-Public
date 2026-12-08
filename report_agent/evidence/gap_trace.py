"""Add entity-grain diagnostic counters without replacing report business fields.

Inputs are already validated candidate SQL and compiler-generated entity profiles.
This transformation does not execute SQL or certify profile business meaning.
The executor must still check catalog scope, bounds and unchanged report results.
"""
import re


def instrument_gap_trace(candidate_sql, profiles, entity_keys, *, measure='outstandingAmount'):
    import sqlglot
    from sqlglot import exp
    def ident(name):
        if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',name):
            raise ValueError('simple diagnostic identifier required')
        return '['+name+']'
    def select_only(sql):
        trees=sqlglot.parse(sql,read='tsql')
        if len(trees)!=1 or not isinstance(trees[0],exp.Select):raise ValueError('one SELECT required')
        forbidden=(exp.Insert,exp.Update,exp.Delete,exp.Create,exp.Drop,exp.Command,exp.Merge,exp.Into)
        if any(isinstance(n,forbidden) for n in trees[0].walk()):raise ValueError('mutating shape forbidden')
        return trees[0]
    for key in entity_keys:ident(key)
    if not entity_keys:raise ValueError('entity keys required')
    tree=select_only(candidate_sql)
    scopes=[(s,p) for s in tree.find_all(exp.Select) for p in s.expressions
            if p.alias_or_name.casefold()==measure.casefold() and isinstance(p.unalias(),exp.Sum)]
    if len(scopes)!=1:raise ValueError('one direct SUM aggregation scope required')
    aggregate,measure_projection=scopes[0]
    if aggregate.args.get('distinct'):
        raise ValueError('instrumented DISTINCT scope requires separate diagnostic semantics')
    aliases={c.table for c in measure_projection.find_all(exp.Column) if c.table}
    if len(aliases)!=1:raise ValueError('unambiguous contributing entity alias required')
    source_alias=next(iter(aliases));ident(source_alias)
    parameters={};markers=[]
    for kind,profile in profiles.items():
        if not re.fullmatch(r'[a-z][a-z0-9_]{0,15}',kind):raise ValueError('invalid profile kind')
        text=profile['entity_profile_sql']
        for i,value in enumerate(profile['parameters']):
            name='evdiag_'+kind+'_'+str(i)
            if '@'+name in candidate_sql:raise ValueError('diagnostic parameter collision')
            if '%s' not in text:raise ValueError('profile parameter mismatch')
            text=text.replace('%s','@'+name,1);parameters[name]=value
        if '%s' in text:raise ValueError('profile parameter mismatch')
        node=select_only(text);alias='evidence_gap_'+kind
        if any(t.alias_or_name.casefold()==alias.casefold()
               for t in aggregate.walk() if isinstance(t,(exp.Subquery,exp.Table))):
            raise ValueError('diagnostic alias collision')
        sub=exp.Subquery(this=node,alias=exp.TableAlias(this=exp.to_identifier(alias)))
        equality=exp.and_(*[exp.EQ(this=exp.column(k,table=alias),expression=exp.column(k,table=source_alias)) for k in entity_keys])
        aggregate.append('joins',exp.Join(this=sub,side='LEFT',on=equality))
        # Length-prefixed components avoid delimiter collisions and truncation.
        # A MAX-typed first argument prevents CONCAT's bounded-string truncation
        # and ensures SQL Server's minimum two arguments even for one entity key.
        parts=[]
        for key in entity_keys:
            column=ident(source_alias)+'.'+ident(key)
            value='CONVERT(nvarchar(max), '+column+')'
            parts.append("CASE WHEN "+column+" IS NULL THEN '-1:' ELSE CONCAT(CONVERT(nvarchar(20), LEN(CONCAT("+value+", '#')) - 1), ':', "+value+") END")
        identity="CONCAT(CAST('' AS nvarchar(max)), "+', '.join(parts)+')'
        for reason in ['missing_key','no_target','blank_value','ambiguous','available','scope_unknown']:
            marker='evgap_'+kind+'_'+reason
            if any(p.alias_or_name.casefold()==marker.casefold() for p in aggregate.expressions):raise ValueError('diagnostic output collision')
            condition=ident(alias)+'.[reason] IS NULL' if reason=='scope_unknown' else ident(alias)+".[reason] = '"+reason+"'"
            expression=sqlglot.parse_one('SELECT COUNT(DISTINCT CASE WHEN '+condition+' THEN '+identity+' END) AS '+ident(marker),read='tsql').expressions[0]
            aggregate.append('expressions',expression);markers.append(marker)
    current=aggregate
    while current is not tree:
        parent=current.parent
        if not isinstance(parent,exp.Subquery) or not parent.alias:
            raise ValueError('trace propagation currently requires named derived scopes')
        alias=parent.alias;outer=parent.find_ancestor(exp.Select)
        if outer is None:raise ValueError('missing outer SELECT')
        if outer.args.get('distinct') or outer.args.get('group') or outer.args.get('having') or any(
                isinstance(node,exp.AggFunc) for projection in outer.expressions for node in projection.walk()):
            raise ValueError('outer aggregation or DISTINCT requires separate diagnostic semantics')
        if any(p.alias_or_name.casefold() in {m.casefold() for m in markers} for p in outer.expressions):
            raise ValueError('outer diagnostic output collision')
        for marker in markers:outer.append('expressions',exp.alias_(exp.column(marker,table=alias),marker))
        current=outer
    return {'sql':tree.sql(dialect='tsql',pretty=True),'parameters':parameters,
            'diagnostic_columns':markers,'business_columns_replaced':False,
            'counter_scope':'distinct entity identities contributing to each existing report group; reasons may be mixed'}
