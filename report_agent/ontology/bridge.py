"""Freeze a native readback against an existing catalog without database access.

This is a consistency gate, not proof of upstream deployment or business approval.
Semantic proposals stay Manager-only until an independent certification mechanism exists.
"""
from copy import deepcopy
import hashlib
import json
import math
import re

from report_agent.evidence.models import CandidateEvidenceSet,EvidencePack
from report_agent.ontology.adapter import native_context


def _observations(index,known,catalog_hash):
    bundle=index.config.get('runtime_observations')
    if bundle is None:return None
    if bundle.get('version')!=1 or bundle.get('source_catalog_hash')!=catalog_hash:
        raise ValueError('runtime observation source catalog mismatch')
    facts=bundle.get('observations')
    if not isinstance(facts,list):raise ValueError('invalid runtime observations')
    seen=set()
    for fact in facts:
        identity=fact.get('observation_id')
        deps=fact.get('schema_refs');metrics=fact.get('metrics')
        if not isinstance(identity,str) or not identity or identity in seen:
            raise ValueError('invalid or duplicate observation identity')
        seen.add(identity)
        if not isinstance(deps,list) or not deps or not set(deps).issubset(known):
            raise ValueError('observation dependencies outside source catalog')
        if (fact.get('origin')!='readonly-probe' or not fact.get('scope') or not fact.get('collected_at')
                or not re.fullmatch('[a-f0-9]{64}',fact.get('query_sha256',''))):
            raise ValueError('observation lacks read-only provenance')
        if not isinstance(metrics,dict) or any(not isinstance(k,str) or
                not isinstance(v,(str,int,float,bool,type(None))) or
                (isinstance(v,float) and not math.isfinite(v)) for k,v in metrics.items()):
            raise ValueError('observation requires finite scalar measurements')
    return bundle


def freeze_native_export(raw,receipt,index,bindings,source_bindings,*,source_key,report_id):
    if not isinstance(raw,bytes) or len(raw)>1048576:
        raise ValueError('native export must be bytes within the 1 MiB budget')
    if (receipt.get('status')!='native_readback_only'
            or receipt.get('upstream_runtime_exercised') is not True
            or receipt.get('readiness',{}).get('calculated') is not True):
        raise ValueError('ready native live-readback receipt required')
    raw_hash=hashlib.sha256(raw).hexdigest()
    if receipt.get('native_export_sha256')!=raw_hash:
        raise ValueError('native export/readback hash mismatch')
    catalog_hash=index.source_hashes.get(source_key)
    if not catalog_hash:raise ValueError('unknown source catalog')
    if source_key=='u9' and index.config.get('origin')!='live-u9-catalog':
        raise ValueError('U9 bridge requires an existing live physical catalog')
    for source in source_bindings.values():
        if source.get('column_ref_prefix')!=f'schema:{source_key}:column:':
            raise ValueError('native database namespace does not match selected source')
    known={r.ref_id:r for r in index.records if r.source==source_key}
    if any(ref not in known or known[ref].source_hash!=catalog_hash for ref in bindings.values()):
        raise ValueError('bound column is not in the frozen source catalog')
    measured=_observations(index,known,catalog_hash)
    try:
        document=json.loads(raw)
    except json.JSONDecodeError:
        import yaml
        document=yaml.safe_load(raw)
    context=native_context(document,bindings,set(known),catalog_hash,
                           source_bindings=source_bindings)
    # Keep every known column for a bound physical table, not only term attributes.
    owners={known[ref].parent_ref for ref in bindings.values()}
    if not owners or any(owner not in known for owner in owners):
        raise ValueError('bound columns require captured physical table parents')
    def owner(ref):
        parent=known[ref].parent_ref or ref
        if parent not in known or not parent.startswith(f'schema:{source_key}:table:'):
            raise ValueError('observation dependency requires a captured physical table parent')
        return parent
    # Join/coverage observations remain usable only with their complete dependencies.
    while measured:
        expanded=set(owners)
        for fact in measured['observations']:
            if any(owner(ref) in owners for ref in fact['schema_refs']):
                expanded.update(owner(ref) for ref in fact['schema_refs'])
        if expanded==owners:break
        owners=expanded
    refs=tuple(sorted(ref for ref,record in known.items() if ref in owners or record.parent_ref in owners))
    if not owners.issubset(refs):raise ValueError('incomplete expanded table scope')
    if len(refs)>5000:raise ValueError('complete physical/observation scope exceeds 5000 records')
    if any(known[ref].source_hash!=catalog_hash for ref in refs):
        raise ValueError('mixed physical catalog versions')
    corpus=hashlib.sha256(json.dumps({'index':index.index_hash,'native_export':raw_hash,
        'context':context['context_hash']},sort_keys=True).encode()).hexdigest()
    candidate=CandidateEvidenceSet(report_id,catalog_hash,corpus,refs,(),(),(),len(refs))
    pack=EvidencePack.for_planner_direct(candidate)
    result={'candidate_evidence_set':candidate.to_dict(),'evidence_pack':pack.to_dict(),
        'manager_sidecar':deepcopy(context),'source_index_hash':index.index_hash,
        'native_export_sha256':raw_hash,'source_key':source_key,
        'upstream_end_to_end_passed':False,'enterprise_database_accessed':False,
        'sql_executed':False,'runtime_receipt_validation':'local artifact consistency only; not server attestation',
        'generation_scope':'physical catalog only; no uncertified ontology mappings published'}
    result['runtime_observations']=None if measured is None else {
        'version':1,'source_catalog_hash':catalog_hash,
        'observations':deepcopy([fact for fact in measured['observations'] if set(fact['schema_refs']).issubset(refs)])}
    result['bridge_hash']=hashlib.sha256(json.dumps(result,ensure_ascii=False,
        sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
    return result
