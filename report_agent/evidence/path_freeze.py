"""Promote executor-attested structural paths, not model-authored semantics."""
from copy import deepcopy
import hashlib
import json

from report_agent.evidence.index import NormalizedEvidenceIndex
from report_agent.evidence.paths import compile_path,classify_path


def freeze_paths(index, investigation, receipts, fixed_scope):
    catalog={}
    for record in index.records:
        if record.ref_id.startswith('schema:u9:column:'):
            table=record.parent_ref.removeprefix('schema:u9:table:')
            catalog.setdefault(table,[]).append(record.name)
    source_hash=index.source_hashes['u9']
    config=deepcopy(dict(index.config))
    bundle=config.get('runtime_observations',{'version':1,'source_catalog_hash':source_hash,'observations':[]})
    if bundle.get('source_catalog_hash')!=source_hash:raise ValueError('old observation version mismatch')
    observations=list(bundle['observations']);seen={o['observation_id'] for o in observations}
    for path in investigation['paths']:
        if path['source_catalog_hash']!=source_hash or path['scope']!=fixed_scope:
            raise ValueError('path catalog or scope mismatch')
        compiled=compile_path(path['proposal'],catalog,fixed_scope)
        if any(path.get(k)!=v for k,v in compiled.items()):raise ValueError('compiled path was altered')
        verdict=classify_path(path['metrics'])
        if verdict!=path['classification'] or not verdict['status'].startswith('usable'):
            raise ValueError('path measurements do not support promotion')
        matches=[r for r in receipts if r.get('status')=='ok'
                 and r.get('query_sha256')==compiled['query_sha256']
                 and r.get('sql')==compiled['probe_sql'] and r.get('parameters')==compiled['parameters']
                 and r.get('rows')==[path['metrics']] and r.get('collected_at')]
        if not matches:raise ValueError('independent executor receipt required')
        identity='path-'+compiled['proposal_sha256']
        if identity in seen:raise ValueError('duplicate path observation')
        seen.add(identity)
        target=path['proposal']['joins'][-1]['table']+'.'+path['proposal']['value_column']
        observations.append({'observation_id':identity,'origin':'readonly-probe',
            'collected_at':matches[0]['collected_at'],'query_sha256':compiled['query_sha256'],
            'scope':'Fixed entity population '+json.dumps(fixed_scope,ensure_ascii=False,sort_keys=True)
                    +'; individual committed statements, no common snapshot; structural evidence only',
            'schema_refs':compiled['schema_refs'],
            'metrics':{'measurement':'verified_structural_path','path_id':path['path_id'],
                       'target_identifier':target,'extraction_sql':compiled['extraction_sql'],
                       'parameters_json':json.dumps(compiled['parameters'],ensure_ascii=False),
                       'entity_keys_json':json.dumps(fixed_scope['entity_keys']),
                       'usage_rule':compiled['usage_rule'],'business_equivalence_verified':False,
                       **path['metrics'],**verdict}})
    config['runtime_observations']={**bundle,'observations':observations}
    frozen=NormalizedEvidenceIndex(index.version,index.records,index.source_hashes,config)
    manager={'recipient':'current_session_manager','manager_conclusion':investigation.get('manager_conclusion'),
             'proposed_purposes':[{k:p['proposal'][k] for k in ('path_id','purpose')} for p in investigation['paths']],
             'business_mapping_verified':False,'index_hash':frozen.index_hash}
    return frozen,manager
