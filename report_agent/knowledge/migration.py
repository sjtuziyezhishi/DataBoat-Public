"""Shared knowledge retrieval for migration; no credentials, SQL or model access."""
from datetime import date
import json
from pathlib import Path

from core.semantics import SemanticRepository
from core.semantics.projection import project_entries
from report_agent.requirements.confirmation import _sha, _text, _fingerprint


def retrieve_migration_knowledge(request, report_id, *, record_use=True):
    required = {'database','terms','source_id','organization','schema_sha256','on_date','scope'}
    if not isinstance(request,dict) or not required<=set(request) or set(request)-required-{'business_context'}:
        raise ValueError('Explicit knowledge retrieval context required')
    for key in ('database','source_id','organization'):
        _text(request[key], key)
    _fingerprint(request['schema_sha256'])
    date.fromisoformat(request['on_date'])
    for key in ('terms','scope'):
        if not isinstance(request[key],list) or not request[key] or any(not isinstance(x,str) or not x.strip() for x in request[key]):
            raise ValueError('Explicit knowledge terms and task scope required')
    if len(request['terms']) > 20:
        raise ValueError('Knowledge term budget exceeds 20')
    if not Path(request['database']).is_file():
        raise ValueError('Declared knowledge database is unavailable')
    context = {k:v for k,v in request.items() if k not in {'database','business_context'}}
    # Retain the legacy artifact shape/fingerprint while sharing the actual
    # scoped selection and conflict policy with the administrator-facing API.
    repository = SemanticRepository(request['database'])
    shared = repository.retrieve(context, record_use=False)
    selected = shared['entries']
    conflicts = [conflict['term'] for conflict in shared['conflicts']]
    snapshot = {'context':context,'entries':selected,'conflicts':sorted(set(conflicts))}
    fingerprint = _sha(snapshot)
    receipt = repository.store.record_use(selected, 'migration:'+report_id, request['scope'], fingerprint) if selected and record_use else None
    projection = project_entries(selected)
    guides = [{'id':'semantic:'+e['sha256'], 'report_id':report_id,
        'roles':['requirement','data_expert','planner','worker','monolithic','supervisor'],
        'instruction':json.dumps(e,ensure_ascii=False),
        'source_refs':['semantic-entry:'+e['sha256']], 'status':'verified_scoped_knowledge', 'human_approved':False,
        'knowledge_entry_id':e['entry_id'],'knowledge_version':e['version'],'knowledge_sha256':e['sha256']} for e in projection['entries']]
    result={**snapshot,'sha256':fingerprint,'receipt':receipt,'receipt_stage':'retrieved',
            'projection_sha256':projection['sha256'],'guides':guides}
    if request.get('business_context') is not None:
        from core.semantics.consumer_definitions import retrieve_business_knowledge
        business=retrieve_business_knowledge(request['database'],request['business_context'],record_use=record_use)
        business_projection=project_entries(business['entries'])
        result.update(business_definitions=business['entries'],business_conflicts=business['conflicts'],
                      business_context=business['context'],business_receipt=business['receipt'],
                      business_projection_sha256=business_projection['sha256'])
        if business['conflicts']:
            from core.semantics.projection import project_conflicts
            advisory={'unresolved_business_conflicts':project_conflicts(business['conflicts']),
                      'instruction':'Leave affected business decisions pending; do not select a conflicting definition.',
                      'retrieval_sha256':business['sha256']}
            advisory_sha=_sha(advisory)
            guides.append({'id':'semantic-conflict:'+advisory_sha,'report_id':report_id,
                'roles':['requirement','data_expert','planner','worker','monolithic','supervisor'],
                'instruction':json.dumps(advisory,ensure_ascii=False),'source_refs':['semantic-retrieval:'+business['sha256']],
                'status':'semantic_conflict','human_approved':False,'knowledge_conflict_sha256':advisory_sha})
        for entry in business_projection['entries']:
            guides.append({'id':'semantic-definition:'+entry['sha256'],'report_id':report_id,
                'roles':['requirement','data_expert','planner','worker','monolithic','supervisor'],
                'instruction':json.dumps(entry,ensure_ascii=False),
                'source_refs':['semantic-definition:'+entry['sha256']],
                'status':'verified_scoped_knowledge','human_approved':False,
                'knowledge_entry_id':entry['entry_id'],'knowledge_version':entry['version'],
                'knowledge_sha256':entry['sha256']})
        result['sha256']=_sha({key:value for key,value in result.items() if key not in {'sha256','guides','receipt','business_receipt'}})
    return result
