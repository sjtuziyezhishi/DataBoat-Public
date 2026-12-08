"""Compile catalog-bound equality paths; models never supply executable SQL."""
from __future__ import annotations

import hashlib
import json
import re


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[^\W\d][\w ()（）+,，]*', value):
        raise ValueError('simple catalog identifier required')
    return '[' + value + ']'


def compile_path(proposal, catalog, scope):
    """Scope is fixed by the caller. Return one-row probe and keyed extraction."""
    expected = {'path_id', 'purpose', 'joins', 'value_alias', 'value_column', 'target_key'}
    if not isinstance(proposal, dict) or set(proposal) != expected:
        raise ValueError('invalid structured path fields')
    for name in ('path_id', 'purpose'):
        if not isinstance(proposal[name], str) or not 1 <= len(proposal[name]) <= 1000:
            raise ValueError('path identity and purpose required')

    def table_sql(table):
        if not isinstance(table, str) or table not in catalog or not table.startswith('dbo.'):
            raise ValueError('table outside catalog')
        parts = table.split('.')
        if len(parts) != 2:
            raise ValueError('cross database access forbidden')
        return '.'.join(_identifier(p) for p in parts)

    root = scope['root_table']
    table_sql(root)
    aliases = {'r': root}
    root_columns = set(scope['entity_keys'])
    if not root_columns or len(root_columns) > 4:
        raise ValueError('fixed nonempty entity identity required')
    deps = set()

    def column(alias, col):
        if alias not in aliases or col not in catalog[aliases[alias]]:
            raise ValueError('column or earlier alias outside catalog')
        deps.add('schema:u9:column:' + aliases[alias] + '.' + col)
        if alias == 'r':root_columns.add(col)
        return alias + '.' + _identifier(col)

    for key in scope['entity_keys']:column('r', key)
    joins = proposal['joins']
    if not isinstance(joins, list) or not 1 <= len(joins) <= 4:
        raise ValueError('path needs one to four joins')
    clauses = []
    root_join_columns = set()
    for i, join in enumerate(joins, 1):
        if not isinstance(join, dict) or set(join) != {'table', 'on'}:
            raise ValueError('invalid join')
        target = table_sql(join['table'])
        alias = 'j' + str(i)
        predicates = join['on']
        if not isinstance(predicates, list) or not 1 <= len(predicates) <= 4:
            raise ValueError('bounded nonempty equality predicates required')
        lefts = []
        for p in predicates:
            if (not isinstance(p, dict) or not {'left_alias', 'left_column', 'right_column'} <= set(p)
                    or set(p)-{'left_alias','left_column','right_column','comparison'}
                    or p.get('comparison','native') not in ('native','text_exact')):
                raise ValueError('invalid equality predicate')
            lefts.append(column(p['left_alias'], p['left_column']))
            if p['left_alias']=='r':root_join_columns.add(p['left_column'])
        aliases[alias] = join['table']
        conditions=[]
        for left,p in zip(lefts,predicates):
            right=column(alias,p['right_column'])
            if p.get('comparison')=='text_exact':
                left='CONVERT(nvarchar(max), '+left+')'
                right='CONVERT(nvarchar(max), '+right+')'
                conditions.append('('+left+' COLLATE Latin1_General_100_BIN2 = '+right
                                  +' COLLATE Latin1_General_100_BIN2 AND DATALENGTH('+left+') = DATALENGTH('+right+'))')
            else:
                conditions.append(left+' = '+right)
        clauses.append('LEFT JOIN ' + target + ' AS ' + alias + ' ON ' + ' AND '.join(conditions))
    terminal = 'j' + str(len(joins))
    if proposal['value_alias'] != terminal:
        raise ValueError('value must belong to the terminal path table')
    raw_value = column(terminal, proposal['value_column'])
    value = ('CASE WHEN NULLIF(LTRIM(RTRIM(CONVERT(nvarchar(4000), ' + raw_value
             + "))), '') IS NOT NULL THEN " + raw_value + ' END')
    target_key = column(terminal, proposal['target_key'])
    params, filters = [], []
    for f in scope.get('filters', []):
        if set(f) != {'column', 'op', 'value'} or f['op'] not in {'=', '<=', '>='}:
            raise ValueError('invalid fixed scope predicate')
        if not isinstance(f['value'], (str, int, float)) or isinstance(f['value'], bool):
            raise ValueError('scalar scope parameter required')
        filters.append(column('r', f['column']) + ' ' + f['op'] + ' %s')
        params.append(f['value'])
    if scope.get('exclude_path') is not None:
        # The Manager fixes this diagnostic cohort; the model cannot alter scope.
        # Recompile the baseline route instead of accepting caller/model SQL text.
        base_scope={k:v for k,v in scope.items() if k!='exclude_path'}
        excluded=compile_path(scope['exclude_path'],catalog,base_scope)
        predicates=' AND '.join('resolved.'+_identifier(k)+' = r.'+_identifier(k)
                                for k in scope['entity_keys'])
        filters.append('NOT EXISTS (SELECT 1 FROM ('+excluded['extraction_sql']
                       +') AS resolved WHERE '+predicates+')')
        params.extend(excluded['parameters'])
        deps.update(excluded['schema_refs'])
    # r is also used inside the source subquery; all values remain DB parameters.
    source = '(SELECT DISTINCT ' + ', '.join('r.' + _identifier(c) for c in sorted(root_columns))
    source += ' FROM ' + table_sql(root) + ' AS r'
    if filters:source += ' WHERE ' + ' AND '.join(filters)
    source += ') AS r'
    keys = ', '.join('r.' + _identifier(k) for k in scope['entity_keys'])
    missing_key = ' OR '.join("NULLIF(LTRIM(RTRIM(CONVERT(nvarchar(4000), r."
                             + _identifier(c) + "))), '') IS NULL" for c in sorted(root_join_columns))
    missing_key = missing_key or '1=0'
    key_flag = 'MAX(CASE WHEN '+missing_key+' THEN 1 ELSE 0 END)'
    relation = ' FROM ' + source + ' ' + ' '.join(clauses) + ' GROUP BY ' + keys
    grouped = ('SELECT ' + keys + ', '+key_flag+' AS root_key_missing, COUNT_BIG(*) AS join_rows, COUNT_BIG(' + target_key
               + ') AS matched_rows, COUNT_BIG(DISTINCT ' + value + ') AS distinct_values, COUNT_BIG('
               + value + ') AS value_rows' + relation)
    probe = ('SELECT TOP (1) COUNT_BIG(*) AS entity_count, '
             'SUM(CONVERT(bigint,CASE WHEN root_key_missing=0 AND matched_rows>0 THEN 1 ELSE 0 END)) AS matched_entities, '
             'SUM(CONVERT(bigint,CASE WHEN root_key_missing=0 AND join_rows=1 AND matched_rows>0 AND value_rows=1 THEN 1 ELSE 0 END)) AS covered_entities, '
             'SUM(CONVERT(bigint,CASE WHEN root_key_missing=0 AND join_rows>1 THEN 1 ELSE 0 END)) AS fanout_entities, '
             'SUM(CONVERT(bigint,CASE WHEN root_key_missing=0 AND distinct_values>1 THEN 1 ELSE 0 END)) AS ambiguous_entities, '
             'SUM(CONVERT(bigint,CASE WHEN root_key_missing=1 THEN 1 ELSE 0 END)) AS key_missing_entities, '
             'SUM(CONVERT(bigint,CASE WHEN root_key_missing=0 AND join_rows=1 AND matched_rows=0 THEN 1 ELSE 0 END)) AS no_target_entities, '
             'SUM(CONVERT(bigint,CASE WHEN root_key_missing=0 AND join_rows=1 AND matched_rows>0 AND value_rows=0 THEN 1 ELSE 0 END)) AS blank_target_entities '
             'FROM (' + grouped + ') AS path_metrics')
    extraction = ('SELECT ' + keys + ', MAX(' + value + ') AS path_value' + relation
                  + ' HAVING COUNT_BIG(*) = 1 AND '+key_flag+' = 0 AND COUNT_BIG(' + target_key + ') = 1 AND COUNT_BIG(' + value + ') = 1')
    profile = ('SELECT '+', '.join('m.'+_identifier(k) for k in scope['entity_keys'])
               +", CASE WHEN root_key_missing=1 THEN 'missing_key' WHEN join_rows>1 THEN 'ambiguous' "
                "WHEN matched_rows=0 THEN 'no_target' WHEN value_rows=0 THEN 'blank_value' "
                "ELSE 'available' END AS reason FROM ("+grouped+') AS m')
    raw = json.dumps({'proposal': proposal, 'scope': scope}, sort_keys=True, ensure_ascii=False)
    return {'path_id': proposal['path_id'], 'proposal': proposal, 'scope': scope,
            'probe_sql': probe, 'extraction_sql': extraction, 'entity_profile_sql':profile, 'parameters': params,
            'schema_refs': sorted(deps | {'schema:u9:table:' + t for t in aliases.values()}),
            'query_sha256': hashlib.sha256(probe.encode()).hexdigest(),
            'proposal_sha256': hashlib.sha256(raw.encode()).hexdigest(),
            'usage_rule': 'LEFT JOIN keyed extraction on every entity key; preserve unmatched rows. '
                          'Measured structural path only, not original business equivalence.'}


def classify_path(metrics):
    names = ('entity_count', 'matched_entities', 'covered_entities', 'fanout_entities', 'ambiguous_entities')
    if not isinstance(metrics, dict) or not set(names) <= set(metrics):
        raise ValueError('complete path measurements required')
    n = metrics['entity_count']
    if type(n) is not int or n < 0:raise ValueError('invalid entity population')
    values = {}
    for key in names[1:]:
        v = metrics[key]
        if v is None and n == 0:v = 0
        if type(v) is not int or not 0 <= v <= n:raise ValueError('invalid measured count')
        values[key] = v
    if values['covered_entities'] > values['matched_entities']:
        raise ValueError('covered entities must have matched')
    coverage = values['covered_entities'] / n if n else 0.0
    if not n:status = 'empty_population'
    elif values['fanout_entities'] or values['ambiguous_entities']:status = 'ambiguous_or_fanout'
    elif not values['covered_entities']:status = 'no_values'
    elif values['covered_entities'] == n:status = 'usable_full'
    else:status = 'usable_partial'
    return {'status': status, 'coverage': coverage}
