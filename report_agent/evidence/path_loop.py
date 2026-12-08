"""Finite propose/measure loop. Only executor measurements certify path structure."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json

from report_agent.evidence.paths import compile_path, classify_path, _identifier


def catalog_fingerprint(columns):
    return hashlib.sha256(json.dumps(sorted(columns),ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def _safe_execution_error(exc):
    """Allowlisted SQL Server numbers only; never expose message or row values."""
    number=getattr(exc,'number',None)
    if type(number) is not int:
        number=next((v for v in exc.args if type(v) is int),None)
    return {229:'readonly_permission_denied',207:'catalog_column_unavailable',
            208:'catalog_object_unavailable',245:'join_value_type_conversion',
            8114:'join_value_type_conversion',468:'join_collation_conflict'}.get(number)


def investigate_paths(agent, tools, context, *, max_steps=12, checkpoint=None):
    if not 1 <= max_steps <= 20:raise ValueError('step budget must be 1..20')
    if not context.get('catalog_hash') or not context.get('catalog') or not context.get('scope'):
        raise ValueError('catalog version and fixed scope required')
    state={'paths':[], 'attempts':[], 'manager_conclusion':None, 'stop_reason':None}
    current=deepcopy(context);cache={};failure_cache={}
    # Lookups hydrate whole tables already covered by the frozen source snapshot;
    # they must not expand or replace that snapshot under an unchanged hash.
    manifest=current.get('catalog_manifest') or {t:catalog_fingerprint(c) for t,c in current['catalog'].items()}
    if any(manifest.get(t)!=catalog_fingerprint(c) for t,c in current['catalog'].items()):
        raise ValueError('initial catalog outside frozen manifest')
    for _ in range(max_steps):
        attempt={'action':'agent','collected_at':datetime.now(timezone.utc).isoformat()}
        try:
            decision=agent(deepcopy({'context':current,'history':state['attempts'],
                                    'remaining_steps':max_steps-len(state['attempts'])}))
            if not isinstance(decision,dict):raise ValueError('structured model decision required')
            action=decision.get('action');attempt['action']=action
            if action=='finish':
                state.update(manager_conclusion=decision.get('conclusion'),stop_reason='agent_finished')
                break
            if action=='probe':
                compiled=compile_path(decision['proposal'],current['catalog'],current['scope'])
                identity=hashlib.sha256((compiled['probe_sql']+json.dumps(compiled['parameters'],sort_keys=True)).encode()).hexdigest()
                if identity in cache:
                    attempt.update(status='reused',result=deepcopy(cache[identity]))
                elif identity in failure_cache:
                    attempt.update(**failure_cache[identity],reused=True)
                else:
                    try:
                        metrics=tools['execute'](deepcopy(compiled))
                    except Exception as exc:
                        code=_safe_execution_error(exc)
                        if code:
                            failure_cache[identity]={'status':'failed','error_type':type(exc).__name__,'error_code':code}
                        raise
                    classification=classify_path(metrics)
                    measured={**compiled,'metrics':metrics,'classification':classification,
                              'source_catalog_hash':current['catalog_hash'],
                              'collected_at':attempt['collected_at']}
                    cache[identity]=measured
                    attempt.update(status='measured',result=measured)
                    if classification['status'].startswith('usable'):
                        state['paths'].append(deepcopy(measured))
            elif action=='catalog':
                tables=decision['tables']
                if not isinstance(tables,list) or not 1 <= len(tables) <= 6:
                    raise ValueError('request one to six complete tables')
                for table in tables:
                    if not isinstance(table,str) or not table.startswith('dbo.'):
                        raise ValueError('dbo table required')
                    _identifier(table[4:])
                    if table not in manifest:raise ValueError('catalog lookup outside frozen manifest')
                found=tools['catalog'](tables)
                if not isinstance(found,dict) or set(found)!=set(tables):
                    raise ValueError('complete requested catalog required')
                for table,columns in found.items():
                    if not isinstance(columns,list) or not columns or len(columns)!=len(set(columns)):
                        raise ValueError('nonempty complete column list required')
                    for column in columns:_identifier(column)
                    if manifest.get(table)!=catalog_fingerprint(columns):
                        raise ValueError('catalog lookup outside frozen manifest')
                current['catalog'].update(found)
                attempt.update(status='catalog_loaded',result=found)
            elif action=='sample':
                table,columns=decision['table'],decision['columns']
                if table not in current['catalog'] or not isinstance(columns,list) or not 1 <= len(columns) <= 8:
                    raise ValueError('known table and one to eight columns required')
                if any(c not in current['catalog'][table] for c in columns):raise ValueError('unknown sample field')
                rows=tools['sample'](table,columns)
                if not isinstance(rows,list) or len(rows)>10:raise ValueError('sample hard cap exceeded')
                attempt.update(status='sampled',result={'rows':rows,'scope':'at most ten rows; not uniqueness or coverage proof'})
            else:raise ValueError('unknown investigation action')
        except Exception as exc:
            # No raw exception string: database errors can contain row values.
            attempt.update(status='failed',error_type=type(exc).__name__)
            code=_safe_execution_error(exc)
            if code:attempt['error_code']=code
            safe_messages={'request one to six complete tables','dbo table required',
                'complete requested catalog required','nonempty complete column list required',
                'simple catalog identifier required','unknown catalog table',
                'column or earlier alias outside catalog','table outside catalog',
                'value must belong to the terminal path table','invalid structured path fields',
                'path needs one to four joins','invalid equality predicate','invalid join',
                'bounded nonempty equality predicates required','unknown sample field',
                'known table and one to eight columns required','catalog lookup outside frozen manifest',
                'structured model decision required'}
            if type(exc) is ValueError and str(exc) in safe_messages:
                attempt['error_code']=str(exc)
        state['attempts'].append(attempt)
        if checkpoint:checkpoint(deepcopy(state))
    if state['stop_reason'] is None:state['stop_reason']='budget_exhausted'
    state['catalog']=current['catalog']
    if checkpoint:checkpoint(deepcopy(state))
    return state
