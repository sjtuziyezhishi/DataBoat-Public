"""Separate a proven read-only inspection plan from final business approval."""
import sqlglot
from sqlglot import exp
from .contracts import artifact_hash


def definition_edges(facts):
    return {frozenset(((edge['left_table'].casefold(), edge['left_column'].casefold()),
                       (edge['right_table'].casefold(), edge['right_column'].casefold())))
            for edge in facts.get('edges', [])}


def physical_column(column, aliases):
    if not isinstance(column, exp.Column) or column.table.casefold() not in aliases:
        return None
    return aliases[column.table.casefold()], column.name.casefold()


def join_issue(condition, alias, aliases, proven):
    table = aliases[alias]
    if condition is None:
        return '连接 '+table+' 缺少关联键'
    def terms(node):
        if isinstance(node, exp.Paren):
            return terms(node.this)
        return terms(node.this)+terms(node.expression) if isinstance(node, exp.And) else [node]
    for term in terms(condition):
        if not isinstance(term, exp.EQ):
            return '连接 '+table+' 的条件不是已经核实的字段等值关联'
        left = physical_column(term.this, aliases)
        right = physical_column(term.expression, aliases)
        if not left or not right:
            return '连接 '+table+' 的一侧未绑定到明确的来源列'
        related = {term.this.table.casefold(), term.expression.table.casefold()}
        if len(related)!=2 or alias not in related or frozenset([left,right]) not in proven:
            return '未找到连接键的定义证据：'+'.'.join(left)+' ↔ '+'.'.join(right)
    return None


def prove_selected_plan(requirement,candidate,contract,sql,*,problems=None):
    def reject(message):
        if problems is not None:
            problems.append(message)
        return None

    facts=candidate.get('technical_relationship_evidence',{}).get('relations',{})
    if not facts or not candidate.get('selected_fields'):
        return reject('没有可用于核验连接或组织过滤的定义证据')
    if set(requirement.get('scope',{}))!={'organization'}:
        return reject('当前样本证明无法覆盖全部确认范围：'+', '.join(sorted(requirement.get('scope',{}))))
    scope=requirement['scope']['organization']
    if scope.get('state')!='confirmed':return reject('组织范围尚未绑定到已确认值')
    tree=sqlglot.parse_one(sql,read='tsql');source=tree.args['from_'].this
    tables=[source]+[j.this for j in tree.args.get('joins',[])]
    aliases={t.alias_or_name.casefold():((t.db or 'dbo')+'.'+t.name).casefold() for t in tables}
    if len(aliases)!=len(tables):return reject('同一别名绑定了多个来源表')
    proven=definition_edges(facts)
    visited={source.alias_or_name.casefold():aliases[source.alias_or_name.casefold()]}
    for join in tree.args.get('joins',[]):
        alias=join.this.alias_or_name.casefold()
        visited[alias]=aliases[alias]
        issue=join_issue(join.args.get('on'),alias,visited,proven)
        if issue:return reject(issue)
    where=tree.args.get('where')
    if where is None or not isinstance(where.this,exp.EQ):
        return reject('未找到可核验的组织列与 @org 参数的等值过滤')
    condition=where.this;pair=physical_column(condition.this,aliases)
    roles={(r['table'].casefold(),r['column'].casefold()) for r in facts.get('scope_roles',[]) if r['role']=='orgcode'}
    if pair not in roles:
        return reject('无法证明 '+('.'.join(pair) if pair else '当前过滤字段')+' 是登记的组织编码列')
    if not isinstance(condition.expression,exp.Parameter) or condition.expression.name!='org':
        return reject('组织列没有绑定到已声明的 @org 参数')
    if contract.get('aggregation_mode')=='grouped_v1':
        groups=tree.args.get('group')
        if not groups or not any(physical_column(g,aliases)==(aliases[source.alias_or_name.casefold()],'id') for g in groups.expressions):
            return reject('汇总没有保留来源明细的 ID 分组键')
    return {'policy':'selected-plan-technical-proof-v1','query_contract_sha256':artifact_hash(contract),
            'selected_fields_sha256':artifact_hash(candidate['selected_fields']),
            'definition_evidence_sha256':artifact_hash(facts),'business_approved':False}


def valid_preview_proof(candidate):
    proof=candidate.get('execution_resolution') or {}
    return (proof.get('policy')=='selected-plan-technical-proof-v1'
            and proof.get('query_contract_sha256')==artifact_hash(candidate.get('query_contract') or {})
            and proof.get('selected_fields_sha256')==artifact_hash(candidate.get('selected_fields') or {})
            and proof.get('definition_evidence_sha256')==artifact_hash(candidate.get('technical_relationship_evidence',{}).get('relations',{})))
