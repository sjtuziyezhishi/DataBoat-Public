"""Field diagnostics from trusted typed receipts; never compare SQL strings.

Without an explicit unique business key the only permitted value metric is a
column multiset. It does not prove that values belong to the correct records.
"""
from collections import Counter
import json

from .result_equivalence import _cell


_TYPES = {'text', 'decimal', 'integer', 'boolean', 'date', 'datetime', 'binary'}


def _columns(table, limit):
    columns = table['columns']; rows = table['rows']
    names = [c['name'] for c in columns]
    if not names or any(not isinstance(n, str) or not n for n in names) or len(set(names)) != len(names):
        raise ValueError('Invalid column contract')
    if 'row_multiplicities' in table:
        from .complete_relation import exact_relation_counters
        if table.get('complete_relation', {}).get('page_rows', limit+1) > limit:
            raise ValueError('Exact relation page budget exceeded')
        exact_relation_counters(table)
        weights = table['row_multiplicities']
    else:
        if not isinstance(rows, list) or len(rows) > limit:
            raise ValueError('Incomplete or over-budget result')
        weights = [1] * len(rows)
    if any(not isinstance(row, list) or len(row) != len(names) for row in rows):
        raise ValueError('Invalid row shape')
    result = {}
    for i, column in enumerate(columns):
        try:
            if column['type'] not in _TYPES: raise ValueError('Unsupported type')
            values = [_cell(row[i], column['type']) for row in rows]
            result[column['name']] = (column['type'], values)
        except (ValueError, TypeError, KeyError):
            result[column['name']] = (column.get('type'), None)
    return result, sum(weights), weights


def _key_map(columns, keys, count):
    if len(set(keys)) != len(keys) or any(k not in columns or columns[k][1] is None for k in keys):
        raise ValueError('Missing or untyped business key')
    result = {}
    for i in range(count):
        key = tuple(columns[k][1][i] for k in keys)
        if any(value == ('null',) for value in key) or key in result:
            raise ValueError('Null or duplicate business key')
        result[key] = i
    return result


def _candidate_key_groups(columns, keys, weights):
    if len(set(keys))!=len(keys) or any(k not in columns or columns[k][1] is None for k in keys):
        raise ValueError('Missing or untyped candidate business key')
    groups={}
    for i,weight in enumerate(weights):
        key=tuple(columns[k][1][i] for k in keys)
        groups.setdefault(key,[]).append((i,weight))
    return groups


def compare_fields(reference, candidate, *, reference_sha, candidate_sha, context, views, max_rows=5000):
    """Always return diagnostics; unavailable measurements are never invented.

    Expected fields define the denominator. An all-fields number is available
    only at full measurement coverage; the observed-only mean is separate.
    Extra candidate rows penalize keyed cell accuracy. Extra columns are listed
    but do not create new reference fields in the correctness denominator.
    """
    result = {'metric_version': 'field-accuracy-v2-keyed-multiset', 'state': 'not_comparable',
              'field_accuracy': None, 'observed_field_accuracy': None, 'cell_accuracy': None,
              'value_overlap_accuracy': None,
              'evaluation_coverage': 0, 'schema_presence_accuracy': None,
              'expected_fields': 0, 'evaluated_fields': 0, 'correct_fields': 0,
              'views': [], 'sql_similarity_used': False, 'human_approved': False}
    try:
        if type(max_rows) is not int or max_rows < 1 or not views:
            raise ValueError('Finite budget and views required')
        if not isinstance(context, dict) or not {'target_id', 'data_version', 'parameters'} <= context.keys():
            raise ValueError('Explicit context required')
        if not context['target_id'] or not context['data_version']: raise ValueError('Empty context')
        frozen = json.dumps(context, sort_keys=True, ensure_ascii=False)
        for receipt, sha in [(reference, reference_sha), (candidate, candidate_sha)]:
            if receipt.get('cpt_sha256') != sha: raise ValueError('Artifact mismatch')
            if json.dumps(receipt.get('context'), sort_keys=True, ensure_ascii=False) != frozen:
                raise ValueError('Execution context mismatch')
            if 'comparison_authorized' in receipt and type(receipt['comparison_authorized']) is not bool:
                raise ValueError('Invalid comparison authorization flag')
            if receipt.get('comparison_authorized') is False:
                raise ValueError('comparison_not_authorized')
            if receipt.get('complete') is not True or receipt.get('truncated') is not False:
                raise ValueError('Incomplete execution')
        seen = set(); present = 0; matched_cells = 0; expected_cells = 0
        overlap_matches = 0; overlap_cells = 0
        all_keyed = True; unknown_denominator = False; value_measurements_available = True
        for spec in views:
            key = spec['id']
            if not isinstance(key, str) or not key or key in seen: raise ValueError('Duplicate/invalid view')
            seen.add(key)
            view = {'id': key, 'fields': [], 'comparison_scope': 'unavailable'}
            result['views'].append(view)
            a = reference.get('views', {}).get(key); b = candidate.get('views', {}).get(key)
            if a is None:
                view['reason'] = 'reference_view_unavailable'; unknown_denominator = True; continue
            try: ca, na, wa = _columns(a, max_rows)
            except (ValueError, KeyError, TypeError):
                view['reason'] = 'invalid_reference_view'; unknown_denominator = True; continue
            result['expected_fields'] += len(ca)
            try: cb, nb, wb = _columns(b, max_rows) if b is not None else ({}, 0, [])
            except (ValueError, KeyError, TypeError):
                view['reason'] = 'invalid_candidate_view'; continue
            present += len(ca.keys() & cb.keys())
            view.update(reference_rows=na, candidate_rows=nb, extra_fields=sorted(cb.keys() - ca.keys()))
            keys = spec.get('keys', [])
            if not isinstance(keys, list) or any(not isinstance(k, str) or not k for k in keys):
                view['reason'] = 'invalid_business_keys'; continue
            keyed = bool(keys); all_keyed &= keyed
            try:
                if keyed and any(n != 1 for n in wa):
                    raise ValueError('Duplicate reference business key in exact relation multiplicity')
                ia = _key_map(ca, keys, len(wa)) if keyed else {}
                ib = _candidate_key_groups(cb, keys, wb) if keyed and b is not None else {}
            except ValueError:
                view['reason'] = 'business_key_not_unique_or_unavailable'
                value_measurements_available = False
                for name,(kind,values) in ca.items():
                    state='missing' if name not in cb and values is not None else 'not_comparable'
                    view['fields'].append({'name':name,'reference_type':kind,'state':state,
                                           'matched_cells':0 if state=='missing' else None,
                                           'reason':'missing_output_field' if state=='missing' else view['reason']})
                    if state=='missing':result['evaluated_fields']+=1
                continue
            view['comparison_scope'] = 'unique_business_key' if keyed else 'column_multiset_only'
            if not na and not nb and not (spec.get('allow_empty') is True and spec.get('empty_reason')):
                view['reason'] = 'empty_only_is_not_correctness_evidence'; continue
            for name, (kind, av) in ca.items():
                field = {'name': name, 'reference_type': kind, 'state': 'not_comparable',
                         'matched_cells': None, 'expected_cells': None}
                view['fields'].append(field)
                if av is None:
                    field['reason'] = 'invalid_reference_type'; continue
                bv = cb.get(name)
                if bv is not None and bv[1] is None:
                    field['reason'] = 'invalid_candidate_type'; continue
                denominator = (sum(max(1 if k in ia else 0,sum(n for _,n in ib.get(k,[])))
                                   for k in ia.keys()|ib.keys()) if keyed else max(na, nb))
                if bv is None:
                    matches = 0; field['state'] = 'missing'
                elif bv[0] != kind:
                    matches = 0; field.update(state='incorrect', reason='type_mismatch')
                elif keyed:
                    # A duplicate candidate key is a measurable incorrect
                    # relation, not an unavailable reference. Count exact
                    # keyed value multiplicities without choosing a row.
                    matches = sum(min(1,sum(weight for i,weight in ib.get(k,[])
                                            if av[index]==bv[1][i])) for k,index in ia.items())
                    field['state'] = 'correct' if matches == denominator else 'incorrect'
                else:
                    ac = Counter(); bc = Counter()
                    for value, count in zip(av, wa): ac[value] += count
                    for value, count in zip(bv[1], wb): bc[value] += count
                    matches = sum((ac & bc).values())
                    field['state'] = 'correct' if ac == bc else 'incorrect'
                field.update(candidate_type=bv[0] if bv else None, matched_cells=matches,
                             expected_cells=denominator, value_accuracy=100 * matches / denominator if denominator else None)
                result['evaluated_fields'] += 1
                result['correct_fields'] += field['state'] == 'correct'
                overlap_matches += matches; overlap_cells += denominator
                if keyed: matched_cells += matches; expected_cells += denominator
        total = result['expected_fields']; measured = result['evaluated_fields']
        result['expected_field_denominator_complete'] = not unknown_denominator
        if total:
            result['evaluation_coverage'] = measured / total if not unknown_denominator else None
            result['schema_presence_accuracy'] = 100 * present / total if not unknown_denominator else None
        if measured: result['observed_field_accuracy'] = 100 * result['correct_fields'] / measured
        if total and measured == total and not unknown_denominator:
            result['field_accuracy'] = result['observed_field_accuracy']
            if value_measurements_available:
                # A registered empty scenario can establish its field interface,
                # but contains no cells from which to measure value accuracy.
                result['value_overlap_accuracy'] = 100 * overlap_matches / overlap_cells if overlap_cells else None
                if all_keyed: result['cell_accuracy'] = 100 * matched_cells / expected_cells if expected_cells else None
            result['state'] = 'measured'
        elif measured: result['state'] = 'partially_measured'
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        result.update(state='not_comparable', reason=str(error), field_accuracy=None, cell_accuracy=None)
    return result
