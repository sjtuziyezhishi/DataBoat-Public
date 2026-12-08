"""Freeze executor-owned bounded samples into the real model evidence path.

A JSON dump beside a job is not evidence supplied to its Agent. Receipts here
are bound to deterministic probe plans; no statistical or business equivalence
is inferred from a few rows. Callers must use the normal readonly SQL gate.
"""
import hashlib,json
from copy import deepcopy
from .index import NormalizedEvidenceIndex
from report_agent.execution.shared_validation import validate_evidenced_read_only_sql, validated_supporting_refs


def freeze_sample_receipts(index, plans, receipts):
    if len(plans)!=len(receipts):raise ValueError('One sample receipt required per plan')
    if index.config.get('origin')!='live-u9-catalog' or index.config.get('live_schema_hash')!=index.source_hashes.get('u9'):
        raise ValueError('Verified live schema required')
    scope={r.ref_id for r in index.records}
    config=deepcopy(dict(index.config));observations=[]
    old=config.get('runtime_observations')
    if old:
        if old.get('source_catalog_hash')!=index.source_hashes['u9']:raise ValueError('Observation catalog mismatch')
        observations=list(old['observations'])
    seen={r['observation_id'] for r in observations}
    for plan,receipt in zip(plans,receipts):
        sql=plan['sql'];refs=plan['schema_refs'];limit=plan['max_rows']
        digest=hashlib.sha256(sql.encode()).hexdigest()
        if type(limit) is not int or not 1<=limit<=20 or not refs or not set(refs)<=scope:
            raise ValueError('Invalid bounded sample plan')
        validate_evidenced_read_only_sql(sql,limit,'tsql',tuple(refs))
        if (receipt.get('status')!='ok' or receipt.get('sql')!=sql or receipt.get('query_sha256')!=digest
            or not receipt.get('collected_at') or not isinstance(receipt.get('rows'),list)
            or len(receipt['rows'])>limit):raise ValueError('Sample executor receipt mismatch')
        if any(not isinstance(row,dict) or len(row)>20 for row in receipt['rows']):raise ValueError('Bounded sample shape required')
        rows=json.dumps(receipt['rows'],ensure_ascii=False,sort_keys=True)
        identity='sample-'+hashlib.sha256((digest+receipt['collected_at']+rows).encode()).hexdigest()
        if identity in seen:raise ValueError('Duplicate sample observation')
        seen.add(identity)
        observations.append({'observation_id':identity,'origin':'readonly-probe','collected_at':receipt['collected_at'],
            'query_sha256':digest,'schema_refs':list(refs),'scope':plan['scope'],
            'metrics':{'measurement':'bounded_readonly_sample','sample_rows_json':rows,
                       'sample_row_count':len(receipt['rows']),'sample_limit':limit,
                       'precision_scope':'preview values as received; not exact financial result certification',
                       'business_equivalence_verified':False,'population_coverage_verified':False}})
    bundle={'version':1,'source_catalog_hash':index.source_hashes['u9'],'observations':observations}
    # Bind the complete accumulated packet, not just the newest sample or the
    # catalog. This is the same executor-owned bundle boundary consumed by the
    # retriever, evidence preparation and model provenance validators.
    bundle['source_bundle_hash']=hashlib.sha256(json.dumps(
        bundle,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    valid=validated_supporting_refs(bundle,scope)
    if valid!={item['observation_id'] for item in observations}:
        raise ValueError('Sample observations do not satisfy frozen supporting evidence contract')
    config['runtime_observations']=bundle
    return NormalizedEvidenceIndex(index.version,index.records,index.source_hashes,config)
