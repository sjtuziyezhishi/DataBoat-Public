"""Extract technical relationship evidence from saved SQL definitions; never execute it."""
from collections import deque
import heapq
import hashlib
import re
import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope


def extract_relations(rows):
    edges=[];roles=[];failures=[]
    for row in rows:
        definition=row.get('definition') or ''
        if not definition:continue
        if re.search(r'(?i)(password|pwd|user id|providerstring)\s*=',definition):
            failures.append({'object':row['object_name'],'reason':'sensitive_definition_excluded'});continue
        digest=hashlib.sha256(definition.encode()).hexdigest()
        body=definition
        match=re.search(r'(?is)\bAS\s+BEGIN\b(.*)\bEND\s*;?\s*$',definition)
        if match:body=match.group(1)
        try:trees=sqlglot.parse(body,read='tsql')
        except sqlglot.errors.SqlglotError:
            failures.append({'object':row['object_name'],'reason':'definition_not_parsed'});continue
        for tree in trees:
            if tree is None:continue
            for scope in traverse_scope(tree) or []:
                sources={alias.casefold():source for alias,source in scope.sources.items() if isinstance(source,exp.Table)}
                def physical(column):
                    if not isinstance(column,exp.Column):return None
                    table=sources.get(column.table.casefold())
                    if table is None:return None
                    return (table.db or 'dbo')+'.'+table.name,column.name
                for projection in scope.expression.expressions:
                    if projection.alias_or_name.lower() not in {'orgcode','orgname'}:continue
                    column=projection.this if isinstance(projection,exp.Alias) else projection
                    value=physical(column)
                    if value:roles.append({'role':projection.alias_or_name.lower(),'table':value[0],'column':value[1],
                        'source_object':row['object_name'],'source_sha256':digest})
                for join in scope.expression.args.get('joins',[]):
                    condition=join.args.get('on')
                    if condition is None or condition.find(exp.Or):continue
                    for equal in condition.find_all(exp.EQ):
                        left,right=physical(equal.this),physical(equal.expression)
                        if not left or not right or left[0].casefold()==right[0].casefold():continue
                        edge={'left_table':left[0],'left_column':left[1],'right_table':right[0],'right_column':right[1],
                            'source_object':row['object_name'],'source_sha256':digest,
                            'join_example':join.sql(dialect='tsql',comments=False),'business_approved':False}
                        if edge not in edges:edges.append(edge)
    return {'edges':edges,'scope_roles':roles,'failures':failures,'business_approved':False}


def connect_tables(required,edges,*,max_tables=20):
    """A technical candidate path, not cardinality/business proof.

    Shared organization/currency/item dimensions must not create a shortcut
    between transaction tables. They may only be a requested endpoint.
    """
    if not required:return []
    spelling={n.casefold():n for e in edges for n in (e['left_table'],e['right_table'])}
    graph={}
    for e in edges:
        a,b=e['left_table'].casefold(),e['right_table'].casefold()
        weight=1 if 'id' in {e['left_column'].casefold(),e['right_column'].casefold()} else max_tables+1
        graph.setdefault(a,{})[b]=min(graph.get(a,{}).get(b,weight),weight)
        graph.setdefault(b,{})[a]=min(graph.get(b,{}).get(a,weight),weight)
    selected={required[0].casefold()}
    for target in [n.casefold() for n in required[1:]]:
        queue=[(0,n,[n]) for n in sorted(selected)];heapq.heapify(queue);seen=set();found=None
        while queue:
            cost,current,path=heapq.heappop(queue)
            if current in seen:continue
            seen.add(current)
            if current==target:found=path;break
            if current not in selected and re.search(r'(?i)organization|currency|uom|itemmaster|supplier|warehouse|cbo_wh$',current):continue
            for neighbor in sorted(graph.get(current,[])):
                if neighbor not in seen:heapq.heappush(queue,(cost+graph[current][neighbor],neighbor,path+[neighbor]))
        if found is None:return None
        selected.update(found)
        if len(selected)>max_tables:raise ValueError('Technical relationship closure exceeds table budget')
    return [spelling.get(n,next((r for r in required if r.casefold()==n),n)) for n in sorted(selected)]
