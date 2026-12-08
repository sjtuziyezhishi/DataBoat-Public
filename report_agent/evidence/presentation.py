"""Project indexed records into a closed set of model-visible references."""

from copy import deepcopy
from report_agent.evidence.diagnostics import record_kind


def closed_schema_records(catalog, refs):
    refs = tuple(dict.fromkeys(refs))
    visible = set(refs) & set(catalog)
    records = []
    for ref in refs:
        if ref not in visible:
            continue
        record = deepcopy(catalog[ref])
        if record.get('ref_id', ref) != ref:
            raise ValueError('schema record identity does not match catalog key')
        record['record_kind'] = record_kind(ref, record)
        record['parent_record_available'] = bool(record.get('parent_ref') in visible)
        # Physical identifiers from dictionaries are not online verification.
        live_catalog = (record.get('verification_origin') == 'live-u9-catalog'
                        and record.get('metadata_source_hash') == record.get('source_hash'))
        record['verified_in_database'] = True if live_catalog else 'unknown'
        record['relation_refs'] = [value for value in record.get('relation_refs', ()) if value in visible]
        if record.get('parent_ref') not in visible:
            record['parent_ref'] = ''
        records.append(record)
    return records


def model_schema_records(catalog, refs):
    """Lossless column names/labels/terms with table-level provenance inheritance."""
    from report_agent.evidence.schema_scope import live_schema_contract, TABLE_PREFIX, COLUMN_PREFIX, table_owner
    contract = live_schema_contract(catalog, refs)
    if not contract:
        return closed_schema_records(catalog, refs)
    refs = tuple(refs)
    groups = []
    for ref in refs:
        if not ref.startswith(TABLE_PREFIX):
            continue
        table = catalog[ref]
        columns = [catalog[value] for value in refs
                   if value.startswith(COLUMN_PREFIX) and table_owner(value) == ref]
        groups.append(dict(ref_id=ref, name=table['name'], description=table['display_name'],
            object_type=table.get('object_type','table'),
            terms=list(table['terms']), column_ref_prefix=COLUMN_PREFIX + ref[len(TABLE_PREFIX):] + '.',
            column_format=['name','description','terms'],
            columns=[[c['name'],c['display_name'],list(c['terms'])] for c in columns],
            catalog_column_count=len(columns), verified_in_database=True,
            verification_scope='catalog_existence_and_type_only'))
    return groups


def model_payload(value):
    """Apply the historical complete-table presentation at the model boundary only.

    Internal validation continues to use the complete, original record catalog.
    Physical refs are reconstructible from each table's column_ref_prefix and name.
    """
    if isinstance(value, list):
        return [model_payload(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        if key in {'schema_records', 'candidate_schema_records'} and isinstance(item, list) and item and all(
                isinstance(row, dict) and row.get('ref_id') for row in item):
            catalog = {row['ref_id']: row for row in item}
            if len(catalog) != len(item):
                raise ValueError('Duplicate physical schema references')
            if any(row.get('verification_origin') == 'live-u9-catalog' for row in item):
                result[key] = model_schema_records(catalog, tuple(catalog))
                continue
        result[key] = model_payload(item)
    return result
