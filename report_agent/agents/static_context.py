"""Validate reserved structural context at the last stage-agent boundary."""
from copy import deepcopy

from report_agent.evidence.schema_scope import COLUMN_PREFIX, TABLE_PREFIX, live_schema_contract
from report_agent.evidence.static_modules import validated_static_module_refs

STATIC_MODULE_ROLES = frozenset(('data_expert', 'planner', 'worker', 'monolithic'))
STATIC_MODULE_GUIDANCE = (
    'static_module_evidence contains literal-free source-code structure, not executed '
    'queries, approved business mappings, filter values or measured cardinality. '
    'Its fact IDs are supplementary citations only when explicitly allowed by '
    'generation_contract; they never authorize identifiers or replace physical citations. '
    'Use only the visible complete physical catalog; retain explicit pending reasons.'
)


def static_module_supporting_refs(evidence):
    bundle = evidence.get('static_module_evidence')
    if bundle is None:
        return set()
    rows = evidence.get('schema_records')
    catalog = ({row['ref_id']: row for row in rows} if rows is not None
               else dict(evidence.get('record_catalog', {})))
    refs = tuple(ref for ref in catalog if ref.startswith((TABLE_PREFIX, COLUMN_PREFIX)))
    contract = live_schema_contract(catalog, refs)
    if not contract:
        raise ValueError('Static supporting facts require the bound visible catalog')
    return validated_static_module_refs(bundle, record_catalog=catalog, selected_schema_refs=refs,
                                         source_catalog_hash=contract['source_catalog_hash'])


def isolate_static_module_context(stage, context):
    result = dict(context or {})
    evidence = dict(result['evidence']) if isinstance(result.get('evidence'), dict) else {}
    top = result.pop('static_module_evidence', None)
    nested = evidence.pop('static_module_evidence', None)
    if 'evidence' in result and isinstance(result['evidence'], dict):
        result['evidence'] = evidence
    if stage not in STATIC_MODULE_ROLES:
        return result
    if top is not None and nested is not None:
        raise ValueError('Ambiguous static module context locations')
    bundle = top if top is not None else nested
    if bundle is None:
        return result
    rows = (result.get('candidate_schema_records') if top is not None
            else evidence.get('schema_records'))
    if rows is None:
        rows = list(evidence.get('record_catalog', {}).values())
    if not isinstance(rows, (list, tuple)) or any(not isinstance(row, dict) for row in rows):
        raise ValueError('Static module context requires a visible complete catalog')
    catalog = {row['ref_id']: row for row in rows if isinstance(row.get('ref_id'), str)
               and row['ref_id'].startswith((TABLE_PREFIX, COLUMN_PREFIX))}
    if len(catalog) != sum(isinstance(row.get('ref_id'), str)
                          and row['ref_id'].startswith((TABLE_PREFIX, COLUMN_PREFIX)) for row in rows):
        raise ValueError('Duplicate static module catalog records')
    contract = live_schema_contract(catalog, tuple(catalog))
    if not contract:
        raise ValueError('Static module context requires a bound complete live catalog')
    validated_static_module_refs(bundle, record_catalog=catalog, selected_schema_refs=tuple(catalog),
                                 source_catalog_hash=contract['source_catalog_hash'])
    if top is not None:
        result['static_module_evidence'] = deepcopy(bundle)
    else:
        evidence['static_module_evidence'] = deepcopy(bundle)
    return result
