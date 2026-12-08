"""Bound the parent rows, not the contributing children, of a grouped preview."""
from copy import deepcopy
import sqlglot
from sqlglot import exp
from .execution import _bind,validate_parameters
from .contracts import artifact_hash


def bound_parent_groups(sql,contract,parameters,fetch,limit):
    if contract.get('aggregation_mode')!='grouped_v1':return sql,contract,None
    tree=sqlglot.parse_one(sql,read='tsql');source=tree.args['from_'].this
    alias=source.alias_or_name
    groups=tree.args.get('group')
    keys=[g for g in groups.expressions if isinstance(g,exp.Column) and g.table.casefold()==alias.casefold() and g.name.casefold()=='id'] if groups else []
    if len(keys)!=1:return sql,contract,None
    key=keys[0]
    # Remove optional child joins only when no filter or retained join depends
    # on them. This selects parent IDs; it never limits child rows before SUM.
    joins=tree.args.get('joins',[])
    where=tree.args.get('where')
    needed={c.table.casefold() for c in where.find_all(exp.Column)} if where else set()
    kept=[]
    for join in reversed(joins):
        target=join.this.alias_or_name.casefold()
        if str(join.args.get('side','')).upper()=='LEFT' and target not in needed:continue
        kept.append(join.copy())
        needed.update(c.table.casefold() for c in join.find_all(exp.Column))
    projections=[exp.alias_(key.copy(),'preview_parent_id',quoted=True)]
    lookups=[(source,key,'preview_parent_id')]
    for join in reversed(kept):
        target=join.this;condition=join.args.get('on')
        ids=[c for equal in condition.find_all(exp.EQ) for c in (equal.this,equal.expression)
             if isinstance(c,exp.Column) and c.table.casefold()==target.alias_or_name.casefold() and c.name.casefold()=='id'] if condition else []
        if ids:
            label='preview_lookup_'+str(len(lookups));projections.append(exp.alias_(ids[0].copy(),label,quoted=True));lookups.append((target,ids[0],label))
    probe=tree.copy();probe.set('expressions',projections)
    probe.set('joins',list(reversed(kept)));probe.set('group',None);probe.set('order',None)
    probe=probe.distinct().order_by(key.copy()).limit(limit)
    validate_parameters(parameters,contract['parameters'])
    query=_bind(probe,parameters).sql(dialect='tsql',comments=False)
    rows=fetch(query,limit)
    if not isinstance(rows,list) or len(rows)>limit:raise ValueError('Parent key budget exceeded')
    values=[r.get('preview_parent_id') for r in rows]
    if any(type(v) is not int for v in values) or len(values)!=len(set(values)):raise ValueError('Unique numeric parent IDs required')
    lookup_proofs=[]
    for target,column,label in lookups:
        ids={r.get(label) for r in rows if r.get(label) is not None}
        if any(type(v) is not int for v in ids):raise ValueError('Numeric lookup IDs required')
        if not ids:continue
        physical=target.copy();physical.set('alias',None)
        duplicate='SELECT TOP (1) [ID],COUNT_BIG(*) AS duplicate_count FROM '+physical.sql(dialect='tsql')+' WHERE [ID] IN ('+','.join(str(v) for v in sorted(ids))+') GROUP BY [ID] HAVING COUNT_BIG(*)>1'
        if fetch(duplicate,1):raise ValueError('Preview lookup ID is not unique')
        lookup_proofs.append({'table':physical.sql(dialect='tsql'),'unique_sample_ids':True,'key_count':len(ids),'query_sha256':artifact_hash({'sql':duplicate})})
    predicate=exp.In(this=key.copy(),expressions=[exp.Literal.number(v) for v in values]) if values else exp.EQ(this=exp.Literal.number(1),expression=exp.Literal.number(0))
    tree=tree.where(predicate)
    bounded=deepcopy(contract);bounded['required_predicates']=bounded['required_predicates']+[predicate.sql(dialect='tsql',normalize=True)]
    return tree.sql(dialect='tsql'),bounded,{'policy':'bounded-parent-groups-v2','parent_count':len(values),'parent_probe_sha256':artifact_hash({'sql':query}),'lookup_measurements':lookup_proofs,'contributing_children_truncated':False,'complete':False}
