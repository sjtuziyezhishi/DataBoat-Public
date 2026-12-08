"""Compile administrator-verified lookups without multiplying report rows."""
from pathlib import Path

import sqlglot
from sqlglot import exp

from report_agent.requirements.workflow import _load_checked, _write


def load_saved_source_lookups(path, requirement):
    if not path:
        return None
    book = _load_checked(Path(path))
    if requirement.get('scope', {}).get('organization') != {
            'state': 'confirmed', 'value': book['organization']}:
        return None
    return book


def saved_lookup_runtime(book, runtime):
    target = _load_checked(Path(book['runtime']))
    if target['sha256'] != book['runtime_sha256']:
        raise ValueError('Registered lookup runtime changed')
    route_keys = ('server', 'database', 'data_source')
    source_route = runtime.get('captured_linked_route', {})
    target_route = target.get('captured_linked_route', {})
    if (not all(source_route.get(key) and source_route[key] == target_route.get(key) for key in route_keys)
            or any(runtime.get(key) != target.get(key) for key in ('source_id','profile_id','expected_address'))
            or target_route['database'].casefold() != book['database'].casefold()):
        raise ValueError('Registered lookup does not match the report data source')
    return target


def compile_saved_lookup(tree, ref, field_id, book):
    if not book or not ref:
        return None
    match = next((spec for key,spec in book['fields'].items() if key.casefold()==ref.casefold()),None)
    if not match:
        return None
    source = tree.args.get('from_')
    tables = ([source.this] if source else [])+[join.this for join in tree.args.get('joins',[])]
    anchors = [table.alias_or_name for table in tables if isinstance(table,exp.Table)
               and table.catalog.casefold()==book['database'].casefold()
               and f'{table.db}.{table.name}'.casefold()==match['anchor_table'].casefold()]
    if len(anchors)!=1:
        return None
    trees = sqlglot.parse(match['rows_sql'],read='tsql')
    if len(trees)!=1 or not isinstance(trees[0],exp.Select):
        raise ValueError('Registered lookup requires one row-producing SELECT')
    query = trees[0]
    if any(query.args.get(key) for key in ('limit','offset','distinct','group','having','with_','qualify','order')):
        raise ValueError('Limited or grouped lookup rows could hide ambiguous matches')
    if any(isinstance(node,(exp.AggFunc,exp.Window,exp.Subquery)) for node in query.walk()):
        raise ValueError('Registered lookup rows must expose their original cardinality')
    anchors_in_query = [node for node in query.find_all(exp.Column) if node.table=='__anchor__']
    if not anchors_in_query:
        raise ValueError('Registered lookup must use the current report row')
    for column in anchors_in_query:
        column.set('table',exp.to_identifier(anchors[0],quoted=False))
    projections = {item.alias_or_name:item.this for item in query.expressions if isinstance(item,exp.Alias)}
    if set(projections)!={'entity_key','field_value'} or len(query.expressions)!=2:
        raise ValueError('Registered lookup must expose entity_key and field_value')
    entity,value = (projections[key] for key in ('entity_key','field_value'))

    def single(expression):
        return exp.EQ(this=exp.Count(this=exp.Distinct(expressions=[expression.copy()])),
                      expression=exp.Literal.number(1))

    def all_present(expression):
        return exp.EQ(this=exp.Count(this=expression.copy()),expression=exp.Count(this=exp.Star()))

    query.set('expressions',[exp.Min(this=value.copy())])
    query = query.having(exp.and_(single(entity),single(value),all_present(entity),all_present(value)))
    return exp.alias_(exp.Subquery(this=query),field_id,quoted=True), match


def saved_lookup_notice(label, values, row_count):
    nonempty = sum(value is not None and value!='' for value in values)
    if nonempty==row_count or not row_count:
        return None
    return f'{label}：{nonempty}/{row_count} 行找到唯一对应值；其余记录没有唯一可核验的关联值，已留空。'


def extend_scoped_preview(book, proposal, candidate, requirement, runtime, parameters, root, *, fetch=None):
    """Add saved-source lookups to an already proven detail query."""
    from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog, validate_registered_read_only_sql
    from report_agent.requirements.contracts import artifact_hash
    from report_agent.requirements.execution import _bind, execute_query, native_fetcher, validate_parameters
    from report_agent.requirements.partial_preview import expand_snapshot

    contract = proposal['query_contract']
    if not proposal.get('execution_resolution') or contract.get('aggregation_mode'):
        return None
    tree = sqlglot.parse_one(proposal['sql_proposal'],read='tsql')
    old = {projection.alias_or_name:projection for projection in tree.expressions}
    types = {column['name']:column['type'] for column in contract['columns']}
    looked_up = set()
    projections,columns = [],[]
    for field in requirement['fields']:
        field_id=field['id']
        if field_id in old:
            projections.append(old[field_id]);columns.append({'name':field_id,'type':types[field_id]})
            continue
        lookup=compile_saved_lookup(tree,candidate['selected_fields'].get(field_id),field_id,book)
        if lookup:
            projection,spec=lookup
            projections.append(projection);columns.append({'name':field_id,'type':spec['type']})
            looked_up.add(field_id)
    if not looked_up:
        return None
    binding = saved_lookup_runtime(book,runtime)
    validate_parameters(parameters,contract['parameters'])
    tree.set('expressions',projections)
    sql=_bind(tree.limit(min(contract.get('business_top') or 21,21)),parameters).sql(dialect='tsql',comments=False)
    validate_registered_read_only_sql(sql,21,RegisteredNamespaceCatalog(binding['resources']),
                                     default_database=binding['database'])
    context={'base':contract,'book':book['sha256'],'candidate':candidate['sha256']}
    plan={'probe_sql':sql,'columns':columns,'source_id':binding['source_id'],'max_rows':20,
          'query_sha256':artifact_hash({'sql':sql}),'parameters_sha256':artifact_hash(parameters),
          'contract_sha256':artifact_hash(context)}
    target=root/'saved-source-lookups'/(artifact_hash({'plan':plan})+'.json')
    if target.exists():
        return _load_checked(target)['result']
    snapshot=execute_query(plan,fetch or native_fetcher(binding))
    issues=[]
    for index,col in enumerate(columns):
        key=col['name']
        if key not in looked_up:
            continue
        values=[row[index] for row in snapshot['rows']]
        label=next(f['label'] for f in requirement['fields'] if f['id']==key)
        notice=saved_lookup_notice(label,values,len(values))
        if notice:
            issues.append({'field_id':key,'severity':'warning','message':notice})
        if values and all(value is None or value=='' for value in values):
            snapshot.setdefault('unretrieved_columns',[]).append(key)
    result={'snapshot':expand_snapshot(snapshot,[f['id'] for f in requirement['fields']]),
            'code':'verified_saved_source_lookup','field_issues':issues}
    receipt={'result':result,'contract_sha256':plan['contract_sha256']}
    _write(target,{**receipt,'sha256':artifact_hash(receipt)})
    return result
