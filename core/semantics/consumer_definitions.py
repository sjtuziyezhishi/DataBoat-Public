"""Explicit business-definition scope for existing consumers, without SQL grants."""
from copy import deepcopy
from pathlib import Path

from .definitions import BusinessDefinitionRepository
from report_agent.requirements.contracts import artifact_hash


def retrieve_business_knowledge(database,context,*,record_use=True):
    return BusinessDefinitionRepository(database,readonly=not record_use).retrieve(context,record_use=record_use)


def assert_current_definition_snapshot(database,context,entries,conflicts):
    current=retrieve_business_knowledge(database,context,record_use=False)
    expected=[(row['entry_id'],row['version'],row['sha256']) for row in entries]
    actual=[(row['entry_id'],row['version'],row['sha256']) for row in current['entries']]
    if expected!=actual or conflicts!=current['conflicts']:
        raise ValueError('Business definition snapshot changed; retain original evidence and regenerate the candidate')
    return current


def assert_current_business_knowledge(candidate):
    if candidate.get('business_knowledge_context') is not None:
        database=candidate.get('business_knowledge_database')
        if not isinstance(database,str) or not database:
            raise ValueError('Business definition current repository binding required')
        return assert_current_definition_snapshot(database,candidate['business_knowledge_context'],
            candidate.get('business_knowledge',[]),candidate.get('business_knowledge_conflicts',[]))


def attach_business_knowledge(candidate,requirement,database,context):
    if candidate.get('sha256')!=artifact_hash(candidate):
        raise ValueError('Business knowledge candidate fingerprint mismatch')
    if (candidate.get('report_id'),candidate.get('revision_id'),candidate.get('requirement_sha256'))!=(
            requirement['report_id'],requirement['revision_id'],artifact_hash(requirement)):
        raise ValueError('Business knowledge requirement binding mismatch')
    snapshot=retrieve_business_knowledge(database,context)
    result=deepcopy(candidate)
    result['business_knowledge']=snapshot['entries']
    result['business_knowledge_context']=deepcopy(context)
    result['business_knowledge_database']=str(Path(database).resolve())
    result['business_knowledge_conflicts']=snapshot['conflicts']
    result['business_knowledge_snapshot_sha256']=snapshot['sha256']
    result['business_knowledge_use_receipt']=snapshot['receipt']
    result['sha256']=artifact_hash(result)
    return result
