"""Private, read-only resolution of saved selections before model SQL planning."""
from pathlib import Path
import json
from report_agent.requirements.contracts import artifact_hash
from report_agent.requirements.generation import compile_query_contract
from report_agent.requirements.selected_projection import resolve_projection,projection_guidance_context
from report_agent.requirements.workflow import _write

POLICY='confirmed-selection-evidenced-id-joins-v12'


def relationship_context(job,requirement,candidate,directory):
    from .discovery import capture_view_definitions, enrich_relationship_runtime
    from .relations import extract_relations
    from report_agent.requirements.selected_projection import direct_lineage
    runtime=json.loads(Path(job['runtime']).read_text(encoding='utf8'))
    definitions=capture_view_definitions(job,runtime,Path(directory)/'discovery')
    runtime=enrich_relationship_runtime(job,runtime,definitions,candidate,Path(directory)/'discovery')
    facts=extract_relations(definitions)
    allowed={(r['schema']+'.'+r['table']).casefold() for r in runtime['resources']}
    facts['edges']=[e for e in facts['edges'] if e['left_table'].casefold() in allowed and e['right_table'].casefold() in allowed]
    facts['scope_roles']=[r for r in facts['scope_roles'] if r['table'].casefold() in allowed]
    evidence={'policy':POLICY,'relations':facts,'direct_view_lineage':direct_lineage(definitions),
              'guidance_sha256':artifact_hash(projection_guidance_context(requirement,candidate))}
    return runtime,definitions,evidence


def resolve_saved_selection(job,requirement,candidate,directory,root):
    guidance_sha256=artifact_hash(projection_guidance_context(requirement,candidate))
    previous=candidate.get('execution_resolution',{})
    if (not candidate.get('knowledge_entries') and not candidate.get('knowledge_conflicts')
            and not candidate.get('business_knowledge') and not candidate.get('business_knowledge_conflicts')
            and previous.get('policy')==POLICY
            and previous.get('selected_fields_sha256')==artifact_hash(candidate.get('selected_fields',{}))
            and previous.get('guidance_sha256')==guidance_sha256):return True
    prior_evidence=candidate.get('technical_relationship_evidence',{})
    prior_policy=prior_evidence.get('policy')
    fallback_changed=(isinstance(prior_policy,str) and prior_policy.startswith('confirmed-selection-evidenced-id-joins-v')
        and prior_evidence.get('guidance_sha256')!=guidance_sha256)
    if fallback_changed or any(isinstance(policy,str) and policy.startswith('confirmed-selection-evidenced-id-joins-v')
           for policy in (previous.get('policy'),candidate.get('selection_resolution_policy'))):
        # Old or changed guidance cannot reuse a previously resolved contract.
        # Preserve its complete candidate history, choices and raw notes, then
        # let the ordinary planner handle instructions this shortcut cannot.
        root=Path(root);_write(root/'candidate-history'/(candidate['sha256']+'.json'),candidate)
        candidate=dict(candidate)
        for key in ('query_contract','planning_pending','execution_resolution','selection_resolution_policy'):
            candidate.pop(key,None)
        candidate['sha256']=artifact_hash(candidate);_write(root/'candidate.json',candidate)
    if candidate.get('knowledge_conflicts') or candidate.get('business_knowledge_conflicts'):return False
    runtime,definitions,evidence=relationship_context(job,requirement,candidate,directory)
    _write(Path(directory)/'job.json',job)
    result=resolve_projection(requirement,candidate,runtime,definitions)
    if result is None:
        if candidate.get('technical_relationship_evidence')!=evidence:
            root=Path(root);_write(root/'candidate-history'/(candidate['sha256']+'.json'),candidate)
            candidate=dict(candidate,technical_relationship_evidence=evidence)
            candidate.pop('query_contract',None);candidate.pop('planning_pending',None)
            candidate.pop('execution_resolution',None)
            candidate['sha256']=artifact_hash(candidate);_write(root/'candidate.json',candidate)
        if candidate.get('query_contract'):
            from report_agent.requirements.technical_preview import prove_selected_plan
            from report_agent.requirements.workflow import _load_checked
            for path in Path(root).glob('planning-*.json'):
                if path.name.endswith('.attempt.json'):continue
                proposal=_load_checked(path)
                if proposal.get('query_contract')!=candidate['query_contract'] or proposal.get('requirement_sha256')!=artifact_hash(requirement):continue
                proof=prove_selected_plan(requirement,candidate,candidate['query_contract'],proposal['sql_proposal'])
                if proof and candidate.get('execution_resolution')!=proof:
                    _write(Path(root)/'candidate-history'/(candidate['sha256']+'.json'),candidate)
                    candidate=dict(candidate,execution_resolution=proof)
                    candidate['sha256']=artifact_hash(candidate);_write(Path(root)/'candidate.json',candidate)
                if proof:break
        return False
    original=candidate['sha256'];root=Path(root)
    _write(root/'candidate-history'/(original+'.json'),candidate)
    status=root/'status.json'
    if status.exists():
        previous=json.loads(status.read_text(encoding='utf8'))
        _write(root/'status-history'/(artifact_hash(previous)+'.json'),previous)
    candidate=dict(candidate,selection_resolution_policy=POLICY)
    candidate.pop('query_contract',None);candidate.pop('planning_pending',None)
    candidate['sha256']=artifact_hash(candidate)
    proposal=compile_query_contract(requirement,candidate,runtime,result['plan'],resolved_columns=result['resolved_fields'])
    proposal['execution_resolution']={**result['evidence'],'policy':POLICY,
        'selected_fields_sha256':artifact_hash(candidate['selected_fields']),'guidance_sha256':guidance_sha256}
    proposal['semantic_status']='selected_mapping_confirmed'
    proposal['origin']='deterministic_verified_lineage_compiler'
    proposal['sha256']=artifact_hash(proposal)
    target=root/('planning-'+candidate['sha256']+'.json')
    if target.exists():
        old=json.loads(target.read_text(encoding='utf8'))
        _write(root/'planning-history'/(artifact_hash(old)+'.json'),old)
    _write(root/'candidate.json',candidate)
    _write(target,proposal)
    _write(root/('planning-'+candidate['sha256']+'.attempt.json'),{'state':'complete','origin':proposal['origin'],'candidate_sha256':candidate['sha256'],'proposal_sha256':proposal['sha256']})
    return True
