"""Generate an independent scoped sample from the fields IT has already saved."""
from report_agent.requirements.contracts import artifact_hash
from report_agent.requirements.partial_preview import (
    expand_snapshot, load_planning_draft, preview_available_fields, record_planning_draft,
)
from report_agent.requirements.workflow import _client, _read, _write


def preview_confirmed_subset(directory,root,requirement,candidate,selection,job):
    accepted=selection['consensus']
    if requirement['metrics'] or requirement.get('sorting'):
        return {'snapshot':None,'code':'grouped_result_unverified'}
    labels={field['id']:field['label'] for field in requirement['fields']}
    reduced={**requirement,'fields':[field for field in requirement['fields'] if field['id'] in accepted]}
    reduced.pop('sha256',None)
    scoped={**candidate,'fields':[field for field in candidate['fields'] if field['field_id'] in accepted],
            'selected_fields':accepted,'requirement_sha256':artifact_hash(reduced),
            'field_selection_evidence':[record for role in selection['roles'].values()
                                        for key,record in role.items() if key in accepted]}
    for name in ('query_contract','execution_resolution','planning_pending','selection_resolution_policy'):
        scoped.pop(name,None)
    runtime=_read(job['runtime'])
    if job.get('discovery_runtime'):
        from .resolution import relationship_context
        runtime,_,evidence=relationship_context(dict(job),reduced,scoped,directory)
        scoped['technical_relationship_evidence']=evidence
    scoped['sha256']=artifact_hash(scoped)
    key=artifact_hash({'candidate':scoped['sha256'],'source':artifact_hash(runtime),'choices':selection['sha256']})
    work=root/'confirmed-field-previews'/key
    expected=list(labels)
    unresolved=selection['returned_fields']+selection['needs_explanation_fields']+selection['conflicts']
    warnings=[{'field_id':field,'severity':'warning','message':labels[field]+
               ('：候选仍待核对，当前未取数。' if field in unresolved else '：尚未保存取数来源。')}
              for field in expected if field not in accepted]
    if not load_planning_draft(work,reduced,scoped):
        if (work/'planning.started.json').exists() or not job.get('model'):
            return {'snapshot':None,'code':'no_bound_plan','field_issues':warnings}
        _write(work/'planning.started.json',{'candidate_sha256':scoped['sha256']})
        from report_agent.requirements.generation import propose_query_contract
        try:
            propose_query_contract(reduced,scoped,runtime,_client(job,work),
                save_draft=lambda draft: record_planning_draft(work,reduced,scoped,draft))
        except Exception as exc:
            _write(work/'planning.diagnostic.json',{'error_type':type(exc).__name__})
    result=preview_available_fields(work,reduced,scoped,runtime,job['parameters'],
                                    lookup_book=job.get('effective_saved_source_lookups'))
    if result['snapshot'] is not None:
        result['snapshot']=expand_snapshot(result['snapshot'],expected)
    from .diagnostics import planning_details
    original_issues=planning_details(work,reduced,scoped)
    if result['snapshot'] is not None:
        missing=set(result['snapshot']['unretrieved_columns'])
        original_issues=[issue for issue in original_issues if issue['field_id'] in missing]
    result['field_issues']=[*warnings,*original_issues,*result.get('field_issues',[])]
    return result
