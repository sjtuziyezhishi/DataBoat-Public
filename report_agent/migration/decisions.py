"""Explicit Manager-entered user decisions, separate from measured DB evidence."""
from copy import deepcopy


def scoped_migration_decisions(packet, source_sha256, dataset_id, definition_ids, schema_refs):
    if packet.get('version') != 1 or packet.get('source_sha256') != source_sha256:
        raise ValueError('migration decision source fingerprint/version mismatch')
    entries=packet.get('decisions')
    if not isinstance(entries,list):raise ValueError('migration decisions must be a list')
    seen=set(); selected=[]; known=set(schema_refs)
    for entry in entries:
        identity=entry.get('id')
        if not isinstance(identity,str) or not identity.strip() or identity in seen:
            raise ValueError('migration decision identity missing/duplicate')
        seen.add(identity)
        targets=entry.get('dataset_ids')
        if not isinstance(targets,list) or not targets or not set(targets)<=set(definition_ids):
            raise ValueError('migration decision references unknown datasets')
        if entry.get('status') != 'user_confirmed_temporary':
            raise ValueError('unsupported migration decision status')
        for field in ('instruction','disclosure','authorization'):
            if not isinstance(entry.get(field),str) or not entry[field].strip():
                raise ValueError('migration decision missing '+field)
        kind=entry.get('kind', 'temporary_substitution')
        if kind not in {'temporary_substitution', 'pending_output'}:
            raise ValueError('unsupported migration decision kind')
        refs=entry.get('schema_refs')
        if not isinstance(refs,list) or not set(refs)<=known:
            raise ValueError('migration decision exceeds captured physical schema')
        if kind == 'pending_output':
            fields=entry.get('missing_output_fields')
            if (not isinstance(fields,list) or not fields
                    or any(not isinstance(name,str) or not name.strip() for name in fields)
                    or len(set(fields)) != len(fields)):
                raise ValueError('pending output requires explicit unique field names')
        elif not refs:
            raise ValueError('migration decision exceeds captured physical schema')
        if dataset_id in targets:selected.append(deepcopy(entry))
    return {'origin':'explicit-user-decision','business_equivalence_verified':False,
            'rule':'Follow these temporary constraints and disclose them. They are not database measurements or final report approval.',
            'decisions':selected}
