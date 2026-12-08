"""Explicit IT sample query; never a whole-report approval or final result."""
from pathlib import Path
from copy import deepcopy
import sqlglot
from sqlglot import exp
from .contracts import artifact_hash
from .execution import prepare_query,execute_query,native_fetcher
from .generation import source_identity
from .workflow import _load_checked,_write


def preview_path(root,candidate,scope_policy=None):
    suffix='-'+artifact_hash(scope_policy) if scope_policy else ''
    if (candidate.get('query_contract') or {}).get('aggregation_mode')=='grouped_v1':suffix+='-parent-groups-v3'
    return Path(root)/('preview-'+candidate['sha256']+suffix+'.json')


def preview_with_timeout_recovery(candidate,requirement,runtime,parameters,root,*,fetch=None,scope_policy=None):
    """At most one smaller read after a confirmed timeout; never weaken scope.

    The failed larger attempt is retained under its original fingerprint. This
    is a sample-performance recovery, never an assertion of a complete report.
    """
    if not isinstance(candidate,dict) or not candidate.get('sha256'):raise ValueError('Preview candidate binding missing')
    prior=preview_path(root,candidate,scope_policy).with_suffix('.attempt.json')
    known_timeout=False
    if prior.exists() and not preview_path(root,candidate,scope_policy).exists():
        from .workflow import _read
        value=_read(prior)
        known_timeout=(value.get('candidate_sha256')==candidate.get('sha256') and value.get('state')=='unknown'
                       and value.get('sqlstate') in {'HYT00','HYT01','S1T00'})
    try:
        if known_timeout:raise TimeoutError('Previously recorded read timeout; original attempt retained')
        return preview_candidate(candidate,requirement,runtime,parameters,root,fetch=fetch,scope_policy=scope_policy)
    except Exception as exc:
        state=exc.args[0] if exc.args and isinstance(exc.args[0],str) else ''
        timeout=isinstance(exc,TimeoutError) or state in {'HYT00','HYT01','S1T00'}
        if not timeout or not scope_policy or scope_policy.get('max_rows',20)<=1:raise
        policy={**scope_policy,'max_rows':1}
        result=preview_candidate(candidate,requirement,runtime,parameters,root,fetch=fetch,scope_policy=policy)
        return {**result,'performance_recovery':{'reason':'query_timeout','sample_limit':1,'original_attempt_retained':True}}


def preview_candidate(candidate,requirement,runtime,parameters,root,*,fetch=None,scope_policy=None):
    root=Path(root)
    if candidate.get('sha256')!=artifact_hash(candidate) or candidate.get('requirement_sha256')!=artifact_hash(requirement):
        raise ValueError('Preview candidate binding mismatch')
    from .technical_preview import valid_preview_proof
    if (candidate.get('planning_pending') and not scope_policy and not valid_preview_proof(candidate)) or any(s['state']!='confirmed' for s in requirement['scope'].values()):
        raise ValueError('Resolve plan scope uncertainties before sample query')
    if parameters!=candidate.get('parameter_values'):
        raise ValueError('Preview parameters changed')
    contract=candidate.get('query_contract')
    if not isinstance(contract,dict):raise ValueError('No validated query contract; system planning incomplete')
    if any(runtime.get(k)!=contract.get(k) for k in ('source_id','database')):
        raise ValueError('Preview runtime identity mismatch')
    if fetch is None:
        identity=source_identity(runtime)
        if not identity or identity!=contract.get('source_identity') or artifact_hash(identity)!=contract.get('source_identity_sha256'):
            raise ValueError('Preview endpoint identity mismatch')
        if any(r not in runtime['resources'] for r in contract['resources']):
            raise ValueError('Preview registered resources changed')
    proposals=[_load_checked(p) for p in root.glob('planning-*.json') if not p.name.endswith('.attempt.json')]
    proposals=[p for p in proposals if p.get('query_contract')==contract and p.get('requirement_sha256')==artifact_hash(requirement)]
    if not proposals:raise ValueError('Bound validated planning proposal required')
    proposal=proposals[-1]
    origin=_load_checked(root/'candidate-history'/(proposal['candidate_sha256']+'.json'))
    if origin.get('requirement_sha256')!=artifact_hash(requirement):raise ValueError('Preview planning origin mismatch')
    sql=proposal['sql_proposal']
    from report_agent.execution.function_policy import validate_charindex_arity
    validate_charindex_arity(sql)
    if scope_policy:
        scope=requirement['scope'].get(scope_policy['scope'],{})
        parameter=scope_policy['parameter']
        if scope.get('state')!='confirmed' or scope.get('value')!=parameters.get(parameter):
            raise ValueError('Preview scope fence does not match confirmed requirement')
        tree=sqlglot.parse_one(sql,read='tsql');tables=list(tree.find_all(exp.Table))
        joined=bool(tree.args.get('joins'))
        if joined and scope_policy.get('join_contract_sha256')!=artifact_hash(contract):
            raise ValueError('Raw preview fence currently supports one flat source only')
        if len(list(tree.find_all(exp.Select)))!=1:raise ValueError('Nested preview fence unsupported')
        table=tree.args['from_'].this
        if not isinstance(table,exp.Table):raise ValueError('Preview source must be registered table')
        full='.'.join([table.catalog or contract['database'],table.db or 'dbo',table.name])
        if full.casefold()!=scope_policy['table'].casefold():raise ValueError('Preview fence table mismatch')
        resources=[r for r in contract['resources'] if '.'.join([r['database'],r['schema'],r['table']]).casefold()==full.casefold()]
        if len(resources)!=1 or not any(c['name']==scope_policy['column'] for c in resources[0]['columns']):
            raise ValueError('Preview fence column is not registered')
        predicate=exp.EQ(this=exp.column(scope_policy['column'],table=table.alias_or_name,quoted=True),
                         expression=exp.Parameter(this=exp.Var(this=parameter)))
        tree=tree.where(predicate,append=True)
        contract=deepcopy(contract)
        contract['required_predicates']=contract['required_predicates']+[predicate.sql(dialect='tsql',normalize=True)]
        sql=tree.sql(dialect='tsql')
    sample_limit=(scope_policy or {}).get('max_rows',20)
    if type(sample_limit) is not int or not 1<=sample_limit<=20:raise ValueError('Invalid bounded preview row count')
    plan=prepare_query(sql,parameters,contract,max_rows=sample_limit)
    target=preview_path(root,candidate,scope_policy);attempt=target.with_suffix('.attempt.json')
    if target.exists():
        cached=_load_checked(target)
        if cached.get('preview_scope_sha256',artifact_hash({}))!=artifact_hash(scope_policy or {}):raise ValueError('Preview scope policy changed')
        return cached
    if attempt.exists():raise ValueError('Preview delivery uncertain; do not replay')
    _write(attempt,{'state':'started','candidate_sha256':candidate['sha256']})
    try:
        actual_fetch=fetch or native_fetcher(runtime)
        from .grouped_preview import bound_parent_groups
        bounded_sql,bounded_contract,group_scope=bound_parent_groups(sql,contract,parameters,actual_fetch,sample_limit)
        if group_scope:plan=prepare_query(bounded_sql,parameters,bounded_contract,max_rows=sample_limit)
        snapshot=execute_query(plan,actual_fetch)
        result={'candidate_sha256':candidate['sha256'],'snapshot':snapshot,'sample_limit':sample_limit,
                'purpose':'IT sample inspection only','automatic_approval':False,
                'preview_scope_sha256':artifact_hash(scope_policy or {}),
                'warnings':candidate.get('planning_pending',[])}
        if group_scope:result['group_scope']=group_scope
        result['sha256']=artifact_hash(result);_write(target,result)
        _write(attempt,{'state':'complete','preview_sha256':result['sha256']});return result
    except Exception as exc:
        sqlstate=exc.args[0] if exc.args and isinstance(exc.args[0],str) and len(exc.args[0])==5 else None
        _write(attempt,{'state':'unknown','candidate_sha256':candidate['sha256'],'error_type':type(exc).__name__,'sqlstate':sqlstate});raise
