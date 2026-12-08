"""Client-boundary events, separate from retrieval and business approval.

An invoke_returned event establishes only that this client returned. It is not
proof of model reasoning, accepted SQL, execution, or company-native QA use.
The private file-driven event contains hashes, never raw payloads or evidence.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import uuid

from .validation import bounded_json, canonical_json, fingerprint, nonempty_text, sha256_text


def payload_entries(payload):
    """Read the exact public rule list at the three supported client boundaries."""
    candidate=payload.get('candidate',{})
    if 'knowledge_entries' in candidate or 'business_knowledge' in candidate:
        return candidate.get('knowledge_entries',[])+candidate.get('business_knowledge',[])
    knowledge=payload.get('knowledge',{})
    if 'entries' in knowledge or 'business_definitions' in knowledge:
        return knowledge.get('entries',[])+knowledge.get('business_definitions',[])
    guides=payload.get('context',{}).get('experience',{}).get('human_guides',[])
    entries=[]
    for guide in guides:
        if guide.get('status')!='verified_scoped_knowledge':continue
        entry=json.loads(guide['instruction'])
        if (entry.get('entry_id'),entry.get('version'),entry.get('sha256'))!=(
                guide['knowledge_entry_id'],guide['knowledge_version'],guide['knowledge_sha256']):
            raise ValueError('Semantic guide projection binding mismatch')
        entries.append(entry)
    return entries


def delivery_event(*,consumer,stage,outcome,payload,entries=None,input_sha256=None,
                   output=None,instructions=None,schema=None,directory=None):
    """Call only after the named operation returns; an exception has no success event."""
    if outcome not in {'invoke_returned','contract_compiled','query_executed'}:
        raise ValueError('Explicit semantic delivery outcome required')
    for name,value in (('consumer',consumer),('stage',stage)):
        nonempty_text(value,name)
    selected=payload_entries(payload) if entries is None else entries
    if not selected:return None
    selected=bounded_json(selected,byte_limit=262144)
    refs=[{key:entry[key] for key in ('entry_id','version','sha256')} for entry in selected]
    for entry in refs:sha256_text(entry['sha256'])
    input_sha256=input_sha256 or fingerprint(payload)
    sha256_text(input_sha256)
    event=dict(schema_version=1,event_id=uuid.uuid4().hex,
        occurred_at=datetime.now(timezone.utc).isoformat(),consumer=consumer,stage=stage,
        outcome=outcome,entries=refs,input_sha256=input_sha256,
        payload_sha256=fingerprint(payload),projection_sha256=fingerprint(selected),
        output_sha256=fingerprint(output),business_approved=False,
        boundary='client.invoke' if outcome=='invoke_returned' else 'deterministic_operation')
    if instructions is not None:event['instructions_sha256']=fingerprint(instructions)
    if schema is not None:event['schema_sha256']=fingerprint(schema)
    event['sha256']=fingerprint(event)
    if directory is not None:persist_delivery(event,directory)
    return event


def persist_delivery(event,directory):
    """Immutable private JSON event, suitable for file-driven run archives."""
    if event is None:return
    if event.get('sha256')!=fingerprint({k:v for k,v in event.items() if k!='sha256'}):
        raise ValueError('Semantic delivery fingerprint mismatch')
    folder=Path(directory);folder.mkdir(parents=True,exist_ok=True,mode=0o700)
    target=folder/(event['event_id']+'.json')
    fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w',encoding='utf8') as stream:
        stream.write(canonical_json(event))
