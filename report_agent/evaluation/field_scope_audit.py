"""Account for every reference output field without certifying business meaning."""


def _pairs(mapping):
    if not isinstance(mapping, dict):
        raise ValueError('Dataset field mapping required')
    pairs = set()
    for dataset, names in mapping.items():
        if (not isinstance(dataset, str) or not dataset or not isinstance(names, list)
                or any(not isinstance(n, str) or not n for n in names)
                or len(names) != len(set(names))):
            raise ValueError('Unique explicit field names required')
        pairs.update((dataset, name) for name in names)
    return pairs


def audit_field_scope(*, reference_fields, required_fields, scored_fields,
                     exclusions, unresolved_dependencies):
    reference, required, scored = map(_pairs, (reference_fields, required_fields, scored_fields))
    if not reference or not required or not scored:
        raise ValueError('Nonempty reference, requirement and scoring inventories required')
    if not scored <= reference:
        raise ValueError('Scored field absent from reference inventory')
    if not isinstance(exclusions, list) or not isinstance(unresolved_dependencies, list):
        raise ValueError('Explicit exclusion and unresolved lists required')
    claimed = set(); invalid = []
    for item in exclusions:
        if not isinstance(item, dict):
            raise ValueError('Exclusion record required')
        pair = (item.get('dataset'), item.get('field'))
        if pair in claimed or pair not in reference or pair in scored:
            raise ValueError('Duplicate, unknown or still-scored exclusion')
        claimed.add(pair)
        refs = item.get('proof_refs')
        if (item.get('reason') not in {'unused_projection', 'u9_added_requirement'}
                or not isinstance(refs, list) or not refs
                or any(not isinstance(r, str) or not r.strip() for r in refs)):
            invalid.append(pair)
    def records(pairs):
        return [{'dataset': d, 'field': f} for d, f in sorted(pairs)]
    missing = required - scored
    unaccounted = reference - scored - claimed
    return {
        'audit_version': 'field-scope-audit-v1',
        'reference_field_count': len(reference), 'required_field_count': len(required),
        'scored_field_count': len(scored), 'excluded_field_count': len(claimed),
        'missing_required_fields': records(missing),
        'required_fields_absent_from_reference': records(required - reference),
        'unaccounted_reference_fields': records(unaccounted),
        'invalid_exclusions': records(invalid),
        'unresolved_dependencies': unresolved_dependencies,
        'scope_complete': not (missing or unaccounted or invalid or unresolved_dependencies),
        'business_validated': False,
        'proof_policy': 'References are declarations for independent review, not automatic semantic approval',
        'scored_fields': records(scored), 'exclusions': exclusions,
    }
