"""Reuse administrator-stored knowledge under exact organization/source/schema scope.

Report-wide approval does not extract or approve field mappings. New knowledge
extraction remains a separate human-reviewed operation through KnowledgeStore.put.
"""
from copy import deepcopy
from datetime import date
from report_agent.requirements.contracts import artifact_hash, load_requirement


def attach_confirmed_knowledge(candidate,requirement,registry,store,on_date,*,scope_bindings=None,retrieval_context=None):
    requirement=load_requirement(requirement)
    date.fromisoformat(on_date)
    if candidate.get('sha256')!=artifact_hash(candidate):raise ValueError('Candidate fingerprint mismatch')
    if (candidate.get('report_id'),candidate.get('revision_id'),candidate.get('requirement_sha256'))!=(
            requirement['report_id'],requirement['revision_id'],artifact_hash(requirement)):
        raise ValueError('Knowledge input requirement binding mismatch')
    organization=requirement['scope'].get('organization',{})
    if organization.get('state')!='confirmed' or not isinstance(organization.get('value'),str) or not organization['value'].strip():
        raise ValueError('Confirmed nonempty organization required for knowledge reuse')
    source_id=registry.get('source_id')
    if not isinstance(source_id,str) or not source_id:raise ValueError('Registered source ID required')
    schema_sha256=registry.get('schema_sha256') or artifact_hash({'resources':registry['resources']})
    allowed_scopes={'field:'+f['id'] for f in requirement['fields']}
    if retrieval_context is not None:
        from core.semantics import validate_context
        retrieval_context=validate_context(retrieval_context)
        if (retrieval_context['source_id']!=source_id or retrieval_context['organization']!=organization['value']
                or retrieval_context['schema_sha256']!=schema_sha256 or retrieval_context['on_date']!=on_date
                or not set(retrieval_context['scope'])<=allowed_scopes):
            raise ValueError('Explicit semantic retrieval context differs from HTML input')
    bindings=scope_bindings or {}
    if not isinstance(bindings,dict) or any(not isinstance(k,str) or not k or
            not isinstance(v,list) or not v or any(not isinstance(x,str) for x in v) or not set(v)<=allowed_scopes for k,v in bindings.items()):
        raise ValueError('Semantic scope bindings must name requested HTML fields')
    entries={};applications={}
    for field in requirement['fields']:
        field_scope='field:'+field['id']
        for term in dict.fromkeys(field[key] for key in ('meaning','label','id')):
            if retrieval_context is not None and term not in retrieval_context['terms']:continue
            matches=store.retrieve(term=term,source_id=source_id,organization=organization['value'],
                                   schema_sha256=schema_sha256,on_date=on_date)
            for entry in matches:
                if entry.get('sha256')!=artifact_hash(entry):raise ValueError('Stored knowledge fingerprint mismatch')
                scopes=set()
                for scope in entry['scope']:scopes.update(bindings.get(scope,[scope]))
                if not scopes<=allowed_scopes or field_scope not in scopes:continue
                if retrieval_context is not None and not scopes<=set(retrieval_context['scope']):continue
                key=(entry['entry_id'],entry['version']);entries[key]=entry
                applications.setdefault(key,set()).add(field_scope)
                if len(entries)>50:raise ValueError('Knowledge entry budget exceeds 50; narrow terms explicitly')
    groups={}
    for key,row in entries.items():
        for field in applications[key]:groups.setdefault((row['term'],row['kind'],field),[]).append(key)
    conflicts=[];blocked=set()
    for (term,kind,field),keys in sorted(groups.items()):
        if len({artifact_hash(entries[key]['content']) for key in keys})>1:
            blocked.update(keys);conflicts.append({'term':term,'kind':kind,'field':field,
                                                  'entry_ids':sorted(k[0] for k in keys)})
    selected_keys=sorted(set(entries)-blocked)
    used_fields=set().union(*(applications[key] for key in selected_keys)) if selected_keys else set()
    frozen=deepcopy(candidate)
    selected=[entries[key] for key in selected_keys]
    frozen['knowledge_entries']=deepcopy(selected)
    if retrieval_context is not None:frozen['knowledge_retrieval_context']=deepcopy(retrieval_context)
    frozen['knowledge_conflicts']=conflicts
    frozen['knowledge_scope_bindings']=deepcopy(bindings)
    frozen['knowledge_use_receipt']=store.record_use(selected,'requirements_retrieval',sorted(used_fields),candidate['sha256']) if selected else None
    frozen['knowledge_context']={'source_id':source_id,'organization':organization['value'],
                                 'schema_sha256':schema_sha256,'on_date':on_date}
    frozen['sha256']=artifact_hash(frozen)
    return frozen
