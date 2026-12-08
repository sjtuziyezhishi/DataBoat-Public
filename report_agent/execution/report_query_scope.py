"""Keep authored report scope separate from bounded deterministic probe SQL.

Opt-in report SQL is an artifact, never an executable probe. Only its independently
bounded wrapper is submitted to the existing physical read-only validation gate.
This module executes nothing and never removes an authored business TOP.
"""
import hashlib
import re
from decimal import Decimal

import sqlglot
from sqlglot import exp

from .safety import UnsafeQueryError, validate_read_only_preamble
from .shared_validation import validate_evidenced_read_only_sql

REPORT_SCOPE_MODE='report_business_scope_v1'
LEGACY_SCOPE_MODE='bounded_query_v1'


def check_scope_mode(mode):
    if mode not in {REPORT_SCOPE_MODE,LEGACY_SCOPE_MODE}:
        raise ValueError('Unknown report query scope mode')
    return mode


def report_scope_contract(mode, max_probe_rows):
    check_scope_mode(mode)
    if type(max_probe_rows) is not int or max_probe_rows<1:
        raise ValueError('Positive finite probe transfer budget required')
    if mode==LEGACY_SCOPE_MODE:
        return {'mode':mode,'max_rows':max_probe_rows,'authored_outer_top_required':True,
                'rule':'Author a bounded outer SELECT TOP within max_rows.'}
    return {'mode':mode,'probe_max_rows':max_probe_rows,'authored_outer_top_required':False,
            'rule':'Preserve the complete authored business population, filters, joins, grouping and parameters. '
                   'Do not add TOP solely to satisfy the preview transfer budget. An authored business TOP '
                   'is preserved exactly and must be justified by original business requirements. The Manager '
                   'validates a separate bounded probe wrapper; no execution or completeness is implied.'}


def _require_pure_select_ast(tree):
    """Reject active nested statements before any vendor serialization."""
    if not isinstance(tree,exp.Select):
        raise UnsafeQueryError('Exactly one report SELECT AST required')
    if any(isinstance(node,(exp.DML,exp.DDL,exp.Command,exp.Into)) for node in tree.walk()):
        raise UnsafeQueryError('Mutating, administrative or SELECT INTO report AST is forbidden')


def _lexical_validation_copy(tree):
    """Mask inert AST string data only for the legacy lexical preamble.

    The original AST must already be one SELECT. Neither the authored artifact
    nor its executable preview uses this disposable copy. Identifiers, numeric
    bounds, functions, operators, joins and subqueries are never masked.
    """
    _require_pure_select_ast(tree)
    lexical=tree.copy();changed=False
    for node in lexical.walk():
        if isinstance(node,exp.National) or isinstance(node,exp.Literal) and node.is_string:
            text=node.this
            if isinstance(text,str) and (any(marker in text for marker in ('--','/*','*/',';'))
                    or re.search(r'\b(?:INSERT|UPDATE|DELETE|MERGE|UPSERT|DROP|ALTER|CREATE|TRUNCATE|GRANT|REVOKE|CALL|EXEC(?:UTE)?|INTO)\b',text,re.I)):
                node.set('this','');changed=True
    try:
        serialized=lexical.sql(dialect='tsql',comments=False)
    except (AttributeError,TypeError,ValueError,sqlglot.errors.SqlglotError) as error:
        raise UnsafeQueryError('Report SELECT AST cannot be safely serialized') from error
    return serialized,changed


def _validate_bounded_report_copy(sql,schema_refs,max_rows,*,identifier_hypotheses=()):
    """Retain the ordinary gate AND exact original AST lineage for inert text."""
    trees=sqlglot.parse(sql,read='tsql')
    if len(trees)!=1 or not isinstance(trees[0],exp.Select):
        raise UnsafeQueryError('Exactly one bounded report validation SELECT required')
    lexical,masked=_lexical_validation_copy(trees[0])
    if not masked:
        return validate_evidenced_read_only_sql(sql,max_rows,'tsql',tuple(schema_refs),
            identifier_hypotheses=identifier_hypotheses)
    from .function_policy import validate_registered_functions
    from .tsql_ast import validate_tsql_ast_with_timeout
    validate_registered_functions(trees[0],raw_sql=sql)
    # The unchanged shared gate still enforces all ordinary physical references,
    # namespaces, native finite TOP and prohibited SQL shapes on the copy. Only
    # inert literal contents differ. A second strict lineage pass then validates
    # the EXACT original bounded AST with its actual values, not the masked one.
    validate_evidenced_read_only_sql(lexical,max_rows,'tsql',tuple(schema_refs),
        identifier_hypotheses=identifier_hypotheses)
    return validate_tsql_ast_with_timeout(sql,tuple(schema_refs),
        identifier_hypotheses=identifier_hypotheses,max_rows=max_rows)


def _reject_known_empty_business_top(tree):
    limit=tree.args.get('limit')
    value=limit.args.get('expression') if limit is not None else None
    sign=1
    if isinstance(value,exp.Neg):
        sign=-1;value=value.this
    if isinstance(value,exp.Literal) and value.is_number and sign*Decimal(value.this)<=0:
        raise UnsafeQueryError('report SQL must not force an empty result with a nonpositive literal TOP')


def prepare_report_query(sql, schema_refs, max_probe_rows, *, identifier_hypotheses=()):
    """Return unchanged authored SQL and a separately gated bounded probe copy."""
    if not isinstance(sql,str) or not sql.strip() or len(sql.encode('utf8'))>256*1024:
        raise UnsafeQueryError('Finite nonempty authored report SQL required')
    if type(max_probe_rows) is not int or max_probe_rows<1:
        raise UnsafeQueryError('Positive finite probe transfer budget required')
    try:
        trees=sqlglot.parse(sql,read='tsql')
    except (sqlglot.errors.ParseError,sqlglot.errors.TokenError) as error:
        raise UnsafeQueryError('Invalid authored report SELECT') from error
    if len(trees)!=1 or not isinstance(trees[0],exp.Select):
        raise UnsafeQueryError('Exactly one authored report SELECT required')
    original=trees[0]
    # The authored artifact can contain explanatory comments. Parse the FULL
    # statement before taking a comment-free validation copy; do not regex-strip
    # content that could hide a second statement or a mutating AST node.
    lexical,_=_lexical_validation_copy(original)
    validate_read_only_preamble(lexical,allow_set_operations=True)
    _reject_known_empty_business_top(original)
    if any(token.token_type.name=='LIMIT' and token.text.upper()=='LIMIT'
           for token in sqlglot.Tokenizer(dialect='tsql').tokenize(sql)):
        raise UnsafeQueryError('Report SQL must use native T-SQL syntax, not LIMIT')
    from .function_policy import validate_registered_functions
    validate_registered_functions(original,raw_sql=sql)
    if original.args.get('into'):
        raise UnsafeQueryError('Report SELECT INTO is forbidden')
    names=[column.alias_or_name for column in original.expressions]
    if (not names or any(not name or name=='*' or column.is_star
                         for name,column in zip(names,original.expressions))
            or len({name.casefold() for name in names})!=len(names)):
        raise UnsafeQueryError('Explicit unique named report outputs required')
    inner=original.copy()
    with_clause=inner.args.pop('with_',None)
    options=inner.args.pop('options',None)
    # Presentation ordering is not legal inside a derived table unless the
    # author supplied TOP/OFFSET. Remove it only from this bounded preview copy.
    removed_order=False
    source_authorization_sql=None
    if inner.args.get('order') and not inner.args.get('limit') and not inner.args.get('offset'):
        # Validate every original ORDER dependency before the preview copy drops
        # presentation ordering. Its columns/subqueries may read physical inputs
        # that do not appear in the projected result. TOP is validation-only.
        authorization=original.copy()
        authorization.set('limit',exp.Limit(expression=exp.Literal.number(max_probe_rows)))
        source_authorization_sql=authorization.sql(dialect='tsql',comments=False)
        _validate_bounded_report_copy(source_authorization_sql,tuple(schema_refs),max_probe_rows,
            identifier_hypotheses=identifier_hypotheses)
        inner.set('order',None);removed_order=True
    projection=', '.join('__report_probe.['+name.replace(']',']]')+']' for name in names)
    wrapper=sqlglot.parse_one('SELECT TOP ('+str(max_probe_rows)+') '+projection+' FROM ('+
        inner.sql(dialect='tsql',comments=False).rstrip(';')+') AS __report_probe',read='tsql')
    if with_clause:wrapper.set('with_',with_clause)
    if options:wrapper.set('options',options)
    probe_sql=wrapper.sql(dialect='tsql',comments=False)
    lineage=_validate_bounded_report_copy(probe_sql,tuple(schema_refs),max_probe_rows,
        identifier_hypotheses=identifier_hypotheses)
    return {'mode':REPORT_SCOPE_MODE,'authored_sql':sql,'authored_sql_sha256':hashlib.sha256(sql.encode()).hexdigest(),
        'probe_sql':probe_sql,'probe_sql_sha256':hashlib.sha256(probe_sql.encode()).hexdigest(),
        'probe_max_rows':max_probe_rows,'probe_presentation_order_removed':removed_order,
        'source_order_authorization_sql_sha256':hashlib.sha256(source_authorization_sql.encode()).hexdigest() if source_authorization_sql else None,
        'authored_scope_modified':False,'probe_executed':False,'business_result_complete':False,
        'lineage':lineage}


def validate_generation_query(sql, max_rows, dialect, schema_refs, *,
                              query_scope_mode=LEGACY_SCOPE_MODE, identifier_hypotheses=()):
    check_scope_mode(query_scope_mode)
    if query_scope_mode==LEGACY_SCOPE_MODE:
        return validate_evidenced_read_only_sql(sql,max_rows,dialect,schema_refs,
            identifier_hypotheses=identifier_hypotheses)
    if dialect.lower() not in {'tsql','sqlserver'}:
        raise UnsafeQueryError('Report business scope requires T-SQL')
    return prepare_report_query(sql,schema_refs,max_rows,identifier_hypotheses=identifier_hypotheses)


def validate_report_substance(sql,max_probe_rows):
    """Apply the existing substantive-report policy on a nonexecuted TOP copy."""
    from .safety import validate_substantive_report_sql
    tree=sqlglot.parse_one(sql,read='tsql')
    if not isinstance(tree,exp.Select):
        raise UnsafeQueryError('Exactly one substantive report SELECT required')
    _require_pure_select_ast(tree)
    _reject_known_empty_business_top(tree)
    # The substantive legacy projection parser requires a literal TOP. Original
    # TOP expressions were already authorized in the separate probe wrapper;
    # this disposable lexical copy is neither authorization nor executable SQL.
    tree.set('limit',exp.Limit(expression=exp.Literal.number(max_probe_rows)))
    validate_substantive_report_sql(tree.sql(dialect='tsql',comments=False))
