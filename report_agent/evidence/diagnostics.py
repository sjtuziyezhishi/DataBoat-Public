"""Offline, count-only diagnostics. No SQL, record names, or error text is emitted."""

KINDS = ('u9_physical_table', 'u9_physical_column',
         'u9_dictionary_field', 'u9_dictionary_entity', 'other')


def record_kind(ref, record):
    """Classify identifier records, not verified database objects."""
    if ref.startswith('schema:u9:table:'):
        return 'u9_physical_table'
    if ref.startswith('schema:u9:column:'):
        return 'u9_physical_column'
    if ref.startswith('schema:u9:'):
        return 'u9_dictionary_field' if record.get('parent_ref') else 'u9_dictionary_entity'
    return 'other'


def evidence_coverage(catalog, refs):
    """Inspect original records before closed_schema_records removes unavailable refs.

    Missing parents are a context gap, never a verdict on SQL or business meaning.
    Physical identifiers can originate in dictionaries; online existence is unknown.
    """
    requested = tuple(refs)
    selected = set(requested)
    visible = selected & catalog.keys()
    counts = dict.fromkeys(KINDS, 0)
    missing_parents = outside_edges = columns_with_table = 0
    represented_tables = set()
    for ref in visible:
        record = catalog[ref]
        kind = record_kind(ref, record)
        counts[kind] += 1
        parent = record.get('parent_ref', '')
        missing_parents += bool(parent and parent not in visible)
        outside_edges += sum(value not in visible for value in record.get('relation_refs', ()))
        if kind == 'u9_physical_column' and parent in visible and record_kind(parent, catalog[parent]) == 'u9_physical_table':
            columns_with_table += 1
            represented_tables.add(parent)
    return {
        'format': 'evoquery.evidence-coverage.v1',
        'requested_records': len(selected),
        'duplicate_requested_refs': len(requested) - len(selected),
        'missing_requested_records': len(selected - visible),
        'record_counts': counts,
        'missing_parent_records': missing_parents,
        'outside_relation_edges': outside_edges,
        'physical_columns_with_visible_table': columns_with_table,
        'physical_tables_without_visible_columns': counts['u9_physical_table'] - len(represented_tables),
        'verified_in_database': 'unknown',
        'business_sufficiency_assessed': False,
    }


def checkpoint_usage(checkpoint):
    """Sum observed attempt costs, counting shared expert preparation only once.

    Cell total_tokens is generation-only in the ablation runner. Standalone and
    amortized totals are deliberately excluded: they repeat preparation costs.
    Missing usage is unknown, never a zero-cost claim. This reports saved attempts,
    not in-flight model calls, and does not establish experiment completion.
    """
    totals = {'preparation': 0, 'generation': 0}
    unknown = invalid = attempts = 0
    items = checkpoint.get('items', {})
    required_preparations = set()
    selected_items = 0
    for key, value in items.items():
        pieces = key.split(':')
        if len(pieces) == 3 and pieces[:2] == ['preparation', 'expert']:
            category = 'preparation'
        elif len(pieces) == 3 and pieces[0] in {'expert', 'planner_direct'} and pieces[1] in {'pipeline_a', 'supervisor_b', 'monolithic_c'}:
            category = 'generation'
            if pieces[0] == 'expert':
                required_preparations.add('preparation:expert:' + pieces[2])
        else:
            continue
        selected_items += 1
        for attempt in [*value.get('attempt_history', ()), value]:
            attempts += 1
            tokens = attempt.get('total_tokens')
            valid = type(tokens) is int and tokens >= 0
            complete = attempt.get('current_usage_complete', attempt.get('usage_complete')) is True
            if valid:
                totals[category] += tokens
            else:
                invalid += 1
            unknown += not (valid and complete)
    missing = len(required_preparations - items.keys())
    return {
        'format': 'evoquery.checkpoint-usage.v1',
        'saved_items': selected_items,
        'saved_attempts': attempts,
        'known_preparation_tokens': totals['preparation'],
        'known_generation_tokens': totals['generation'],
        'known_total_tokens': sum(totals.values()),
        'unknown_usage_attempts': unknown,
        'invalid_token_attempts': invalid,
        'missing_preparation_records': missing,
        'usage_complete': bool(attempts) and not (unknown or missing),
        'includes_inflight_calls': False,
        'experiment_completion_assessed': False,
    }
