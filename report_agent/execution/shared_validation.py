"""Shared physical SQL authorization and typed output provenance for all runners."""
import re
from report_agent.execution.safety import validate_read_only_preamble,UnsafeQueryError

VALIDATION_CONTRACT = ('Output source_refs must include physical schema references for each nonconstant output. '
 'Verified readonly observation IDs may additionally support an output only when all their physical dependencies '
 'are inside the visible frozen Evidence pack. Physical output refs must additionally belong to the query plan. '
 'Supporting measurements never authorize identifiers or replace physical sources. '
 'Bounded SELECT and CTE use the same physical AST gate; a CTE must bound its outer SELECT. '
 'Writes, cross database/schema reads, invented columns and unbounded queries remain forbidden.')

from report_agent.execution.table_sources import TABLE_SOURCE_CONTRACT
VALIDATION_CONTRACT += TABLE_SOURCE_CONTRACT


def validate_evidenced_read_only_sql(sql,max_rows,dialect,schema_refs,*,identifier_hypotheses=()):
    from report_agent.execution.function_policy import validate_charindex_arity
    validate_charindex_arity(sql)
    if dialect.lower() not in {'tsql','sqlserver'}:
        raise UnsafeQueryError('evidenced U9 queries require T-SQL dialect')
    validate_read_only_preamble(sql, allow_set_operations=True)
    import sqlglot
    from sqlglot import exp
    from report_agent.execution.tsql_ast import validate_tsql_ast_with_timeout
    try:trees=sqlglot.parse(sql,read='tsql')
    except sqlglot.errors.ParseError as exc:raise UnsafeQueryError('invalid T-SQL syntax') from exc
    if len(trees)!=1 or not isinstance(trees[0],exp.Select):raise UnsafeQueryError('one SELECT statement required')
    if any(isinstance(node, exp.SetOperation) for node in trees[0].walk()):
        from report_agent.execution.function_policy import validate_registered_functions
        validate_registered_functions(trees[0],raw_sql=sql)
    for table in trees[0].find_all(exp.Table):
        if table.catalog or (table.db and table.db.casefold()!='dbo'):
            raise UnsafeQueryError('cross database/schema access forbidden')
    # CTE outer limits are checked by AST, never inferred from an inner TOP.
    if not re.match(r'^\s*WITH\b',sql,re.I):
        # Preserve the literal TOP syntax gate. AST validation below still
        # checks every set-operation branch and its physical lineage.
        from report_agent.execution.safety import _OUTER_TSQL_TOP
        if _OUTER_TSQL_TOP.match(sql.strip()) is None:
            raise UnsafeQueryError('an explicit outer SELECT TOP is required')
    return validate_tsql_ast_with_timeout(sql,tuple(schema_refs),identifier_hypotheses=identifier_hypotheses,max_rows=max_rows)


def validated_supporting_refs(observations,visible_schema_refs):
    observed={};scope=set(visible_schema_refs)
    if observations:
        if not observations.get('source_catalog_hash') or not observations.get('source_bundle_hash'):raise ValueError('supporting observations must be frozen and catalog bound')
        for item in observations.get('observations',[]):
            identity=item.get('observation_id')
            if not identity or identity in observed:raise ValueError('duplicate/empty supporting evidence identity')
            observed[identity]=item
    return {identity for identity,item in observed.items() if item.get('origin')=='readonly-probe'
            and item.get('collected_at') and item.get('scope')
            and re.fullmatch(r'[a-f0-9]{64}',item.get('query_sha256',''))
            and isinstance(item.get('metrics',{}).get('measurement'),str) and item['metrics']['measurement'].strip()
            and item.get('schema_refs') and set(item['schema_refs']).issubset(scope)}


def validate_output_evidence(coverage,required_columns,constant_columns,physical_scope,observations=None,*,visible_schema_refs=None):
    expected={name.casefold() for name in required_columns};constants={name.casefold() for name in constant_columns}
    names=[entry.output_name.casefold() for entry in coverage]
    if len(names)!=len(set(names)) or set(names)!=expected:raise ValueError('plan output coverage must exactly match source columns')
    scope=set(physical_scope);evidence_scope=set(visible_schema_refs) if visible_schema_refs is not None else scope
    if not scope.issubset(evidence_scope):raise ValueError('planned physical scope exceeds frozen evidence')
    allowed_supporting=validated_supporting_refs(observations,evidence_scope)
    result={}
    for entry in coverage:
        physical=[];supporting=[]
        for ref in entry.source_refs:
            if ref.startswith('schema:'):
                if ref not in scope:raise ValueError('output cites unplanned physical schema: '+entry.output_name+'; '+ref)
                physical.append(ref);continue
            if ref not in allowed_supporting:
                raise ValueError('output cites unknown/unverified supporting evidence: '+entry.output_name+'; '+ref)
            supporting.append(ref)
        if not physical and entry.output_name.casefold() not in constants:raise ValueError('output needs physical source refs: '+entry.output_name)
        result[entry.output_name]={'physical_refs':tuple(physical),'supporting_refs':tuple(supporting)}
    return result
