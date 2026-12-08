"""Finite source-only preparation feedback; preserve every generation attempt."""
from dataclasses import asdict, is_dataclass
from pathlib import Path
import json


def _plain(value):
    return asdict(value) if is_dataclass(value) else value


def _tokens(usage):
    return usage.get("total_tokens", usage.get("input_tokens",0)+usage.get("output_tokens",0))


def feedback_policy(value):
    if value is None:return {'enabled':False,'max_revisions':0,'max_probes':3,'max_samples':3}
    allowed={'enabled','max_revisions','max_probes','max_samples','inventory_file','inventory_sha256','transport_config'}
    if not isinstance(value,dict) or set(value)-allowed:raise ValueError('Invalid evidence feedback configuration')
    if type(value.get('enabled')) is not bool:raise ValueError('Explicit evidence feedback enabled flag required')
    result={'max_revisions':2,'max_probes':3,'max_samples':3,**value}
    for key,cap in [('max_revisions',2),('max_probes',3),('max_samples',3)]:
        if type(result[key]) is not int or not 0<=result[key]<=cap:raise ValueError('Invalid evidence feedback limit: '+key)
    if result['enabled']:
        if not result['max_revisions'] or not all(result.get(k) for k in ('inventory_file','inventory_sha256')):
            raise ValueError('Enabled feedback requires pinned inventory and finite revisions')
    else:result['max_revisions']=0
    return result


def run_revisions(index, *, attempt, revise, max_revisions, checkpoint, gap_decision, recover):
    """A callback never receives evaluator data. Budgets are enforced by prepare.

    The best independently safe SQL survives a later failed revision. Runtime
    usage is counted across attempts including rejected outputs and preparation.
    """
    if type(max_revisions) is not int or not 0<=max_revisions<=2:raise ValueError('Finite evidence revision budget required')
    attempts=[];feedback=[];usages=[];prep_usages=[];tokens=0;prep_tokens=0;complete=True;best=None;best_revision=None;current=index;last=None
    for revision in range(max_revisions+1):
        try:
            row=attempt(current,revision)
            decision=gap_decision(output=row.get('bundle'))
            round_usages=list(row.get('generation_usages',[]))
            tokens+=row.get('generation_tokens',0);prep_tokens+=row.get('preparation_tokens',0)
            prep_usages.extend(row.get('preparation_usages',[]))
            complete=complete and row.get('usage_complete',False)
            if row.get('state')=='generated' or row.get('safe_rejected_sql'):best=dict(row);best_revision=revision
        except Exception as error:
            decision=gap_decision(error)
            error_usages=getattr(error,'usages',())
            if not error_usages and getattr(error,'usage',None) is not None:error_usages=(error.usage,)
            round_usages=[_plain(u) for u in error_usages]
            tokens+=sum(_tokens(u) for u in round_usages)
            prep_tokens+=getattr(error,'preparation_tokens',0)
            prep_usages.extend(_plain(u) for u in getattr(error,'preparation_usages',()))
            complete=complete and getattr(error,'usage_complete',False)
            row={'state':'failed','error_type':type(error).__name__,'message':str(error),
                 'gap_decision':decision,'usage_complete':getattr(error,'usage_complete',False)}
            retained=recover(error,current)
            if retained:
                row.update(retained)
                # A later output-incomplete artifact must not discard already
                # validated source fields from a complete earlier query. Every
                # partial proposal remains in attempts, independent of scoring.
                if best is None or best.get('state')!='generated':
                    best=dict(row);best_revision=revision
        usages.extend(round_usages);row['gap_decision']=decision
        if best_revision==revision:best=dict(row)
        last=dict(row);attempts.append({'revision':revision,'index_hash':current.index_hash,'result':row})
        checkpoint({'state':'running','attempts':attempts,'feedback':feedback})
        # An ordinary error has no model permission to invent a repair. Any
        # explicit structured missing-evidence condition can ask for discovery.
        if not decision.get('conditions') or revision==max_revisions or revise is None:break
        try:
            update=revise(current,decision,revision+1)
            observed=[_plain(u) for u in update.usages];usages.extend(observed)
            complete=complete and getattr(update,'usage_complete',True)
            tokens+=sum(_tokens(u) for u in observed)
            entry={'revision':revision+1,'old_index_hash':current.index_hash,
                   'new_index_hash':update.index.index_hash,'changed':update.changed,
                   'decision':update.decision,'pending':update.pending,'usages':observed,
                   'receipt_count':len(getattr(update,'receipts',())),
                   'query_attempts':getattr(update,'queries_attempted',len(getattr(update,'receipts',())))}
            feedback.append(entry)
            checkpoint({'state':'running','attempts':attempts,'feedback':feedback})
            if not update.changed:break
            current=update.index
        except Exception as error:
            observed=[_plain(u) for u in getattr(error,'usages',())];usages.extend(observed)
            tokens+=sum(_tokens(u) for u in observed);complete=False
            feedback.append({'revision':revision+1,'state':'feedback_unavailable','error_type':type(error).__name__})
            checkpoint({'state':'running','attempts':attempts,'feedback':feedback});break
    result=dict(best or last or {'state':'failed','error_type':'NoAttempt'})
    pending_gap=(best or {}).get('gap_decision') if best_revision!=revision and best else (last or {}).get('gap_decision')
    # Pending conditions and traces never disappear when a previous safe SQL is retained.
    result.update(generation_tokens=tokens,preparation_tokens=prep_tokens,generation_usages=usages,preparation_usages=prep_usages,
        usage_complete=complete, evidence_feedback={'attempts':attempts,'revisions':feedback,
        'selection_policy':'last_complete_source_contract_else_last_safe_partial',
        'max_revisions':max_revisions,'last_gap_decision':last.get('gap_decision') if last else None,
        'pending_gap_decision':pending_gap,'retained_prior_safe_attempt':best is not None and best_revision!=revision,'business_approved':False})
    checkpoint({'state':'terminal','attempts':attempts,'feedback':feedback,'result':result})
    return result,current


def measured_revision_candidates(index, report_id, *, table_budget, max_schema_records, retrieval_budget):
    """Adopt the explicitly selected, completely measured follow-up families.

    Re-running lexical discovery here would erase a newly discovered family
    precisely because its physical name was not previously known to the source.
    This does not grant mapping semantics or expand any preparation budget.
    """
    from report_agent.evidence.models import CandidateEvidenceSet
    import hashlib
    refs=tuple(r.ref_id for r in index.records if r.ref_id.startswith(('schema:u9:table:','schema:u9:column:')))
    tables=[r for r in refs if r.startswith('schema:u9:table:')]
    if not tables or len(tables)>table_budget or len(tables)>retrieval_budget or len(refs)>max_schema_records:
        raise ValueError('Measured feedback selection exceeds complete evidence budget')
    digest=lambda value:hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    return CandidateEvidenceSet(report_id,digest(dict(index.source_hashes)),
        digest({'index_hash':index.index_hash,'policy':'measured-feedback-complete-families-v1',
                'table_budget':table_budget,'max_schema_records':max_schema_records,'retrieval_budget':retrieval_budget}),
        refs,(),(),(),retrieval_budget)
