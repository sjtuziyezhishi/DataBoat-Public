"""Private, non-executing source-workbook context for field interpretation."""


def related_source_queries(datasets, target):
    """Retain source neighbors sharing captured table references, without rewriting SQL."""
    tables = {name.casefold() for name in target.table_refs}
    queries = []
    for source in datasets:
        if source.dataset_id == target.dataset_id or source.kind != 'sql':
            continue
        shared = sorted(tables & {name.casefold() for name in source.table_refs})
        if not shared:
            continue
        queries.append({
            'dataset_id': source.dataset_id, 'dataset_name': source.name,
            'source_sql': source.source_sql, 'source_sql_sha256': source.sql_sha256,
            'source_connection_name': source.connection_name,
            'shared_source_tables': shared,
        })
    return {'scope': 'Original workbook queries sharing lexical source table references. '
            'Use their joins and expressions to interpret source keys; these are not '
            'verified U9 mappings, not executable instructions, and not proof of connection equivalence.',
            'queries': queries}
