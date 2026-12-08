"""Whole-table physical schema scopes. Semantic hypotheses never create columns."""

TABLE_PREFIX = 'schema:u9:table:'
COLUMN_PREFIX = 'schema:u9:column:'


def observation_dependency_closure(all_refs, selected_refs, observations, catalog_hash):
    """Keep measured cross-table facts intact when any participating table is used.

    Retrieval budgets rank seed tables; verified dependency families are additional.
    This never grants access outside the frozen catalog or promotes model guesses.
    """
    from report_agent.execution.shared_validation import validated_supporting_refs
    selected = set(complete_table_refs(all_refs, selected_refs))
    if not observations:
        return tuple(sorted(selected))
    if observations.get('source_catalog_hash') != catalog_hash:
        raise ValueError('observation catalog does not match frozen schema')
    valid = validated_supporting_refs(observations, all_refs)
    dependencies = []
    for item in observations.get('observations', ()):
        if item['observation_id'] not in valid:
            continue
        refs = set(item['schema_refs'])
        triggers = item.get('trigger_schema_refs', item['schema_refs'])
        if (not isinstance(triggers, (list, tuple)) or not triggers
                or any(not isinstance(ref, str) for ref in triggers)
                or not set(triggers).issubset(refs)):
            raise ValueError('observation trigger must reference its measured schema')
        dependencies.append((refs, {table_owner(ref) for ref in triggers}))
    while True:
        owners = {table_owner(ref) for ref in selected}
        expanded = set(selected)
        for refs, trigger_owners in dependencies:
            if owners & trigger_owners:
                expanded.update(complete_table_refs(all_refs, refs))
        if expanded == selected:
            return tuple(sorted(selected))
        selected = expanded


def model_record_catalog(index, refs):
    """Retain measured catalog provenance at the model handoff boundary."""
    from dataclasses import asdict
    wanted = set(refs)
    known = {record.ref_id for record in index.records}
    if not wanted.issubset(known):
        raise ValueError('model catalog exceeds frozen evidence')
    live = index.config.get('origin') == 'live-u9-catalog'
    if live and (not index.config.get('live_schema_hash') or
                 index.config['live_schema_hash'] != index.source_hashes.get('u9') or
                 any(record.source_hash != index.source_hashes['u9'] for record in index.records)):
        raise ValueError('live catalog provenance mismatch')
    counts = {}
    for record in index.records:
        if record.ref_id.startswith(COLUMN_PREFIX):
            owner = table_owner(record.ref_id)
            counts[owner] = counts.get(owner, 0) + 1
    catalog = {}
    for record in index.records:
        if record.ref_id not in wanted:
            continue
        value = asdict(record)
        if live:
            value.update(verified_in_database=True, verification_origin='live-u9-catalog',
                         verification_scope='catalog_existence_and_type_only',
                         metadata_source_hash=index.source_hashes['u9'])
            if record.ref_id.startswith(TABLE_PREFIX):
                value['catalog_column_count'] = counts.get(record.ref_id, 0)
                value['object_type'] = index.config.get('object_types', {}).get(record.ref_id, 'table')
            elif record.ref_id.startswith(COLUMN_PREFIX) and record.ref_id in index.config.get('column_ordinals', {}):
                value['ordinal_position'] = index.config['column_ordinals'][record.ref_id]
        catalog[record.ref_id] = value
    if live:
        live_schema_contract(catalog, wanted)
    return catalog


def table_owner(ref):
    if ref.startswith(TABLE_PREFIX):
        return ref
    if ref.startswith(COLUMN_PREFIX):
        return TABLE_PREFIX + ref[len(COLUMN_PREFIX):].rsplit('.', 1)[0]
    return None


def complete_table_refs(all_refs, selected_refs):
    """Expand any selected table/column to its complete table family, deterministically."""
    known = set(all_refs)
    selected = set(selected_refs)
    if not selected.issubset(known):
        raise ValueError('schema selection exceeds frozen catalog')
    tables = {table_owner(ref) for ref in selected} - {None}
    if not tables or not tables.issubset(known):
        raise ValueError('live schema selection requires an existing physical table')
    result = tuple(sorted(ref for ref in known if table_owner(ref) in tables))
    if any(not any(ref.startswith(COLUMN_PREFIX) and table_owner(ref) == table
                   for ref in result) for table in tables):
        raise ValueError('incomplete live schema: table has no captured columns')
    return result


def live_schema_contract(catalog, refs):
    """Validate the live provenance and whole-table counts before sending model input."""
    if not any(r.get('verification_origin') == 'live-u9-catalog' for r in catalog.values()):
        return None
    refs = tuple(refs)
    if not set(refs).issubset(catalog):
        raise ValueError('incomplete live schema: missing catalog records')
    complete = complete_table_refs(catalog, refs)
    if set(complete) != set(refs):
        raise ValueError('incomplete live schema: selected table columns were truncated')
    hashes = set()
    for ref in complete:
        row = catalog[ref]
        if (row.get('verification_origin') != 'live-u9-catalog'
                or row.get('verified_in_database') is not True
                or not row.get('source_hash')
                or row.get('metadata_source_hash') != row.get('source_hash')):
            raise ValueError('incomplete live schema: invalid catalog provenance')
        hashes.add(row['source_hash'])
    if len(hashes) != 1:
        raise ValueError('incomplete live schema: mixed catalog versions')
    tables = sorted(ref for ref in complete if ref.startswith(TABLE_PREFIX))
    for table in tables:
        count = sum(ref.startswith(COLUMN_PREFIX) and table_owner(ref) == table for ref in complete)
        if count != catalog[table].get('catalog_column_count'):
            raise ValueError('incomplete live schema: captured column count mismatch for ' + table)
    return dict(policy='table-complete-live-v1', physical_identifiers_closed=True,
                source_catalog_hash=next(iter(hashes)), table_count=len(tables),
                column_count=len(complete)-len(tables),
                semantic_mappings_verified=False,
                rule='Use only captured physical identifiers. Business interpretations may remain hypotheses.')


def sql_table_scope(sql, refs):
    """Resolve exact schema-qualified tables before the column AST validator."""
    import sqlglot
    from sqlglot import exp
    statement = sqlglot.parse_one(sql, read='tsql')
    from report_agent.execution.table_sources import normalize_builtin_table_sources
    statement = normalize_builtin_table_sources(statement)
    available = {}
    for ref in refs:
        if ref.startswith(TABLE_PREFIX):
            table = exp.to_table(ref[len(TABLE_PREFIX):], dialect='tsql')
            available[tuple(part.name.casefold() for part in table.parts)] = ref
    ctes = {cte.alias_or_name.casefold() for cte in statement.find_all(exp.CTE)}
    selected = set()
    for table in statement.find_all(exp.Table):
        parts = tuple(part.name.casefold() for part in table.parts)
        if len(parts) == 1 and parts[0] in ctes:
            continue
        matches = [ref for name, ref in available.items()
                   if parts == name or (len(parts) == 1 and name[-1:] == parts)]
        if len(matches) != 1:
            raise ValueError('SQL exceeds live physical table scope: ' + table.sql(dialect='tsql'))
        selected.add(matches[0])
    # The legacy AST schema is keyed by basename, so do not merge same-named tables.
    names = [ref.rsplit('.', 1)[-1].casefold() for ref in selected]
    if len(names) != len(set(names)):
        raise ValueError('ambiguous physical table scope: same name in multiple schemas')
    return complete_table_refs(refs, selected) if selected else tuple(refs)
