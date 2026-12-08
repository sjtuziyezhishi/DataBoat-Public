"""Recover an organization fence using registered definition edges."""
from collections import deque

from sqlglot import exp
from sqlglot.errors import SqlglotError

from .generation import _expression, _table
from .technical_preview import definition_edges, join_issue, physical_column


def _quote(name):
    return '['+name.replace(']', ']]')+']'


def _physical(resource):
    return '.'.join(_quote(resource[key]) for key in ('database','schema','table'))


def remove_unproven_organization_join(plan, candidate):
    """Remove a failed scope-only leaf so a verified route can replace it."""
    if (len(plan['predicates']) != 1 or plan['business_top'] is not None
            or plan['order_by'] or plan['group_by'] or plan['distinct']):
        return plan, {}
    facts = candidate.get('technical_relationship_evidence', {}).get('relations', {})
    roles = {(role['table'].casefold(), role['column'].casefold())
             for role in facts.get('scope_roles', []) if role['role'] == 'orgcode'}
    try:
        condition = _expression(plan['predicates'][0])
        if (not isinstance(condition, exp.EQ) or not isinstance(condition.this, exp.Column)
                or not isinstance(condition.expression, exp.Parameter) or condition.expression.name != 'org'):
            return plan, {}
        scope_alias = condition.this.table.casefold()
        aliases = {}
        failed_scope = None
        for item in (plan['source'], *plan['joins']):
            table = _table(item['table'], item['alias'])
            alias = table.alias_or_name.casefold()
            if alias in aliases:
                return plan, {}
            aliases[alias] = ((table.db or 'dbo') + '.' + table.name).casefold()
            if item is plan['source']:
                continue
            on = _expression(item['on'])
            # The planner can explicitly label its rejected draft filter OrgCode
            # even when that column has no registry evidence. This identifies what
            # to discard only. The replacement must prove a registered scope role.
            if alias == scope_alias and (physical_column(condition.this, aliases) not in roles
                                         and condition.this.name.casefold() == 'orgcode'):
                issue = join_issue(on, alias, aliases, definition_edges(facts))
                if issue:
                    failed_scope = (item, issue)
            elif any(not column.table or column.table.casefold() == scope_alias
                     for column in on.find_all(exp.Column)):
                return plan, {}
    except (ValueError, SqlglotError):
        return plan, {}
    if not failed_scope:
        return plan, {}
    scope_join, issue = failed_scope
    return ({**plan, 'predicates': [], 'joins': [item for item in plan['joins'] if item is not scope_join]},
            {scope_alias: issue})


def organization_filter(plan, candidate, runtime):
    """Use the unique shortest registered route through ID lookups."""
    if plan['predicates']:
        return plan, None
    facts=candidate.get('technical_relationship_evidence',{}).get('relations',{})
    resources={}
    for resource in runtime['resources']:
        name=(resource['schema']+'.'+resource['table']).casefold()
        resources.setdefault(name,[]).append(resource)
    registered={name:items[0] for name,items in resources.items() if len(items)==1}
    columns={name:{col['name'].casefold():col['name'] for col in resource['columns']}
             for name,resource in registered.items()}
    targets={}
    for role in facts.get('scope_roles',[]):
        name,column=role['table'].casefold(),role['column'].casefold()
        if role['role']=='orgcode' and column in columns.get(name,{}):
            targets.setdefault(name,set()).add(columns[name][column])
    if not targets:
        return plan, None
    graph={}
    for edge in facts.get('edges',[]):
        left,right=edge['left_table'].casefold(),edge['right_table'].casefold()
        lc,rc=edge['left_column'].casefold(),edge['right_column'].casefold()
        for src,src_col,dst,dst_col in ((left,lc,right,rc),(right,rc,left,lc)):
            if dst_col=='id' and src_col in columns.get(src,{}) and dst_col in columns.get(dst,{}):
                graph.setdefault(src,set()).add((dst,columns[src][src_col],columns[dst][dst_col]))
    queue=deque()
    used=set()
    for item in (plan['source'],*plan['joins']):
        alias=item['alias'].casefold()
        table=_table(item['table'],item['alias'])
        name=((table.db or 'dbo')+'.'+table.name).casefold()
        if name not in registered or (table.catalog and table.catalog.casefold()!=registered[name]['database'].casefold()):
            continue
        used.add(alias)
        queue.append((name,alias,(),{name}))
    choices=set()
    shortest=4
    while queue:
        name,start,steps,visited=queue.popleft()
        if len(steps)>shortest:break
        if name in targets:
            shortest=len(steps)
            for column in targets[name]:
                choices.add((start,steps,name,column))
            continue
        if len(steps)>=min(shortest,3):continue
        for dst,left,right in sorted(graph.get(name,())):
            if dst not in visited:
                queue.append((dst,start,steps+((dst,left,right),),visited|{dst}))
    if len(choices)!=1:
        return plan, None
    (alias,steps,target,column),=choices
    joins=list(plan['joins'])
    lookups=[]
    for name,left,right in steps:
        next_alias=next('orgscope'+str(i) for i in range(1,len(used)+2) if 'orgscope'+str(i) not in used)
        physical=_physical(registered[name])
        joins.append({'table':physical,'alias':next_alias,'kind':'LEFT',
                      'on':alias+'.'+_quote(left)+' = '+next_alias+'.'+_quote(right)})
        lookups.append((physical,right))
        used.add(next_alias)
        alias=next_alias
    return ({**plan,'joins':joins,'predicates':[alias+'.'+_quote(column)+' = @org']},
            {'table':_physical(registered[target]),'column':column,'lookups':lookups})


def verify_organization_filter(path, organization, fetch):
    for table,id_column in path['lookups']:
        column=_quote(id_column)
        sql=(f'SELECT TOP (1) COUNT_BIG(*) AS duplicate_count FROM {table} '
             f'WHERE {column} IS NOT NULL GROUP BY {column} HAVING COUNT_BIG(*)>1')
        if fetch(sql,1):
            return '组织路径的关联键存在重复，无法保证明细粒度'
    column=_quote(path['column'])
    literal="N'"+organization.replace("'","''")+"'"
    rows=fetch(f'SELECT TOP (1) {column} AS scope_code FROM {path["table"]} WHERE {column}={literal}',1)
    if not rows or rows[0].get('scope_code')!=organization:
        return '已找到组织路径，但在该路径的组织编码列中未核验到所选组织'
    return None
