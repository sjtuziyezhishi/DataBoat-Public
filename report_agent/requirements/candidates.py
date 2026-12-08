"""Deterministic, pending metadata proposals with whole-table evidence closure.

Catalog existence never confirms business meanings, row grain, or join cardinality.
"""
import json
from report_agent.evidence.retriever import EnterpriseEvidenceRetriever
from report_agent.evidence.schema_scope import complete_table_refs, model_record_catalog, table_owner
from report_agent.evidence.clues import _tokens
from .clues import requirement_clues
from .contracts import artifact_hash, load_requirement


def prepare_candidates(requirement, index, manifests, *, table_budget=20,
                       max_schema_records=5000, retrieval_budget=100, knowledge=()):
    requirement=load_requirement(requirement)
    for name, number, cap in [('table_budget',table_budget,20), ('max_schema_records',max_schema_records,5000),
                              ('retrieval_budget',retrieval_budget,5000)]:
        if type(number) is not int or not 1 <= number <= cap:
            raise ValueError(name+' must be a positive integer within '+str(cap))
    # Knowledge must first pass organization/source/schema applicability checks.
    # This low-level adapter cannot authorize arbitrary caller-supplied assertions.
    if knowledge:
        raise ValueError('knowledge requires scoped confirmation integration before ranking')
    if any(record.source not in index.source_hashes or record.source_hash != index.source_hashes[record.source]
           for record in index.records):
        raise ValueError('candidate source identity/hash mismatch')
    retriever=EnterpriseEvidenceRetriever(index,manifests,retrieval_budget=retrieval_budget,
                                        table_budget=table_budget,max_schema_records=max_schema_records)
    result=dict(schema_version=1, report_id=requirement['report_id'], revision_id=requirement['revision_id'],
                parent_revision_id=requirement.get('parent_revision_id'), requirement_sha256=artifact_hash(requirement),
                index_hash=index.index_hash,source_hashes=dict(index.source_hashes),schema_refs=[],schema_records={},
                fields=[], joins=[], filters=requirement['scope'], formulas=requirement['metrics'],missing=[],questions=[])
    try:
        # Existing retriever ranking, supplied with business clues rather than a fake legacy manifest.
        pinned=index.config.get('selected_catalog_tables')
        if pinned is not None:
            if not isinstance(pinned,list) or not pinned or len(pinned)>table_budget or len(set(pinned))!=len(pinned):raise ValueError('Invalid frozen table scope')
            known={record.ref_id for record in index.records};seeds=['schema:u9:table:'+name for name in pinned]
            if not set(seeds).issubset(known):raise ValueError('Frozen table scope not in captured index')
            refs=complete_table_refs(tuple(record.ref_id for record in index.records),seeds)
            evidence={'origin':'frozen_discovery_table_scope','selected_tables':pinned,'index_sha256':index.index_hash}
        else:
            candidates=retriever._rank(requirement['report_id'],requirement_clues(requirement))
            refs=complete_table_refs(tuple(record.ref_id for record in index.records),candidates.schema_refs)
            evidence=candidates.to_dict()
        if len(refs)>max_schema_records:
            raise ValueError('complete schema exceeds context record limit')
        tables={table_owner(ref) for ref in refs if table_owner(ref)}
        if len(tables)>table_budget:
            raise ValueError('complete schema exceeds table budget')
        result['schema_refs']=list(refs)
        result['schema_records']=model_record_catalog(index,refs)
        result['evidence']=evidence
    except ValueError as exc:
        message=str(exc)
        if 'record limit' in message: code='schema_budget_exceeded'
        elif 'table budget' in message: code='table_budget_exceeded'
        elif message=='no matching evidence candidates': code='no_matching_evidence'
        else: raise
        result['missing'].append(dict(code=code,message=message))
    by_ref={record.ref_id:record for record in index.records}
    for field in requirement['fields']:
        terms=set().union(*(_tokens(field[name]) for name in ('id','label','meaning')))
        alternatives=[]
        for ref in result['schema_refs']:
            record=by_ref[ref]
            if not ref.startswith('schema:u9:column:'): continue
            if not terms.intersection(_tokens(record.name)|_tokens(record.display_name)|set(record.terms)): continue
            alternatives.append(dict(ref_id=ref,table_ref=table_owner(ref),source=record.source,
                                     name=record.name,label=record.display_name,evidence_refs=[ref,table_owner(ref)],
                                     semantic_status='pending',grain_status='unknown',organization_status='unknown'))
        result['fields'].append(dict(field_id=field['id'],status='pending',alternatives=alternatives))
        if not alternatives: result['missing'].append(dict(code='field_mapping_missing',field_id=field['id'],message='No physical column proposal; investigation required'))
    result['missing'].append(dict(code='semantic_confirmation_pending',message='Metadata does not establish business mapping, organization, grain, filters or joins'))
    for role,text in [('finance','Confirm business meanings, grain, organization, date and currency scope.'),
                      ('it','Confirm physical sources and selected columns; supply investigated join keys and cardinality evidence.')]:
        result['questions'].append(dict(question_id='report-'+role,revision=1,role=role,scope='report',text=text))
    # Check the actual model projection, not duplicated private archive metadata.
    from .generation import _candidate_view
    from report_agent.evidence.presentation import model_payload
    from report_agent.agents.payload_transport import factor_schema_records,restore_schema_records
    visible=model_payload(_candidate_view(result))
    compact=factor_schema_records(visible)
    if restore_schema_records(compact)!=visible:raise ValueError('Non-lossless candidate schema transport')
    payload=json.dumps(compact,ensure_ascii=False,sort_keys=True,separators=(',',':'))
    if len(payload)>1048576 or len(payload.encode('utf-8'))>1048576:
        raise ValueError('candidate model input exceeds byte/character limit; narrow tables explicitly')
    result['sha256']=artifact_hash(result)
    return result
