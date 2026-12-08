"""Make authored source scope explicit without importing target answers."""
import hashlib
import sqlglot
from sqlglot import exp


def source_scope_contract(sql):
    result={'origin':'original_u8_authored_sql','source_sql_sha256':hashlib.sha256(sql.encode()).hexdigest(),
            'status':'requires_source_investigation','target_mapping_verified':False,
            'limitations':'Outer source SELECT requirements only; not proof of all inner dependencies or business equivalence.'}
    try:
        statements=sqlglot.parse(sql,read='tsql')
        if len(statements)!=1 or not isinstance(statements[0],exp.Select):return result
        tree=statements[0];origin=tree.args.get('from_');requirements=[]
        def split(node):
            if isinstance(node,exp.And):split(node.this);split(node.expression)
            else:requirements.append(node.sql(dialect='tsql',comments=False))
        if tree.args.get('where'):split(tree.args['where'].this)
        result.update(status='static_outer_select',
            root_relations=[origin.this.sql(dialect='tsql',comments=False)] if origin else [],
            join_requirements=[j.sql(dialect='tsql',comments=False) for j in tree.args.get('joins',[])],
            where_requirements=requirements,
            having_requirement=tree.args['having'].sql(dialect='tsql',comments=False) if tree.args.get('having') else None,
            usage_rule='Preserve source entity roles and each authored scope requirement. Disclose any unresolved target translation explicitly; never silently substitute another entity or omit a filter.')
    except (sqlglot.errors.SqlglotError,ValueError):pass
    return result
