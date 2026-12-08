"""Exact typed result comparison. SQL text is deliberately not an input."""
from collections import Counter
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import json
import re


def _cell(value, kind):
    if value is None:
        return ('null',)
    if kind == 'text' and isinstance(value, str):
        return ('text', value)
    if kind == 'binary' and isinstance(value, str) and re.fullmatch(r'(?:[0-9A-F]{2})*', value):
        return ('binary', value)
    if kind in ('decimal', 'integer') and not isinstance(value, (bool, float)):
        try:
            number = Decimal(str(value))
        except InvalidOperation:
            raise ValueError('Invalid numeric result') from None
        if not number.is_finite() or kind == 'integer' and number != number.to_integral_value():
            raise ValueError('Nonfinite or nonintegral result')
        return (kind, number)
    if kind == 'boolean' and type(value) is bool:
        return (kind, value)
    if kind == 'date' and isinstance(value,str):
        return (kind,date.fromisoformat(value).isoformat())
    if kind == 'datetime' and isinstance(value,str):
        match=re.fullmatch(r'(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:[.,](\d{1,7}))?(Z|[+-]\d{2}:\d{2})?',value)
        if not match:raise ValueError('Exact extended ISO datetime with up to seven fractional digits required')
        fraction=(match[3] or '').ljust(7,'0');zone=match[4] or ''
        # Python versions differ: some reject 7 digits, others silently truncate.
        # Validate calendar/time using six digits but retain all seven for scoring.
        parsed=datetime.fromisoformat(match[1]+'T'+match[2]+'.'+fraction[:6]+('+00:00' if zone=='Z' else zone))
        base=parsed.replace(microsecond=0).isoformat()
        return (kind,base[:19]+'.'+fraction+base[19:])
    raise ValueError('Result type does not match its declared contract')


def _table(table, limit):
    if 'row_multiplicities' in table:
        from .complete_relation import exact_relation_counters
        if table.get('complete_relation', {}).get('page_rows', limit + 1) > limit:
            raise ValueError('Exact relation page budget exceeded')
        schema, rows, _ = exact_relation_counters(table)
        return schema, rows
    columns = table['columns']
    names = [c['name'] for c in columns]
    allowed = {'text', 'decimal', 'integer', 'boolean', 'date', 'datetime', 'binary'}
    if not names or any(not isinstance(n, str) or not n for n in names) or len(set(names)) != len(names):
        raise ValueError('Invalid or duplicate column name')
    if any(c['type'] not in allowed for c in columns):
        raise ValueError('Unsupported result type')
    if len(table['rows']) > limit:
        raise ValueError('Result budget exceeded; do not truncate and score')
    order = sorted(range(len(names)), key=lambda i: names[i])
    schema = tuple((columns[i]['name'], columns[i]['type']) for i in order)
    rows = []
    for row in table['rows']:
        if not isinstance(row, list) or len(row) != len(columns):
            raise ValueError('Invalid result row width')
        rows.append(tuple(_cell(row[i], columns[i]['type']) for i in order))
    return schema, rows


def compare_receipts(reference, candidate, *, reference_sha, candidate_sha,
                     context, views, max_rows=5000):
    """Receipts come from a trusted executor, not from the generation model.

    Context must identify a stable data version, not merely a timestamp guessed
    by the model. Paths/hashes bind artifacts; they are not digital attestations.
    """
    if type(max_rows) is not int or max_rows < 1 or not views:
        raise ValueError('A finite row budget and view contract are required')
    if not isinstance(context, dict) or not {'target_id', 'data_version', 'parameters'} <= context.keys():
        raise ValueError('Explicit comparable execution context is required')
    if not context['target_id'] or not context['data_version']:
        raise ValueError('Target and stable data version cannot be empty')
    # Compare JSON-normalized context, including distinctions such as null/empty.
    frozen = json.dumps(context, sort_keys=True, ensure_ascii=False)
    for receipt, expected_sha in [(reference, reference_sha), (candidate, candidate_sha)]:
        if receipt.get('cpt_sha256') != expected_sha:
            raise ValueError('Result receipt belongs to a different CPT')
        if json.dumps(receipt.get('context'), sort_keys=True, ensure_ascii=False) != frozen:
            return {'state': 'not_comparable', 'score': None, 'reason': 'execution_context_mismatch', 'views': []}
        if 'comparison_authorized' in receipt and type(receipt['comparison_authorized']) is not bool:
            raise ValueError('Invalid comparison authorization flag')
        if receipt.get('comparison_authorized') is False:
            return {'state':'not_comparable','score':None,'reason':'comparison_not_authorized','views':[]}
        if receipt.get('complete') is not True or receipt.get('truncated') is not False:
            return {'state': 'not_comparable', 'score': None, 'reason': 'incomplete_result', 'views': []}
    results = []
    for spec in views:
        key = spec['id']
        if not isinstance(key, str) or not key or key in [r['id'] for r in results]:
            raise ValueError('Invalid/duplicate view contract')
        a = reference.get('views', {}).get(key)
        b = candidate.get('views', {}).get(key)
        if a is None:
            results.append({'id': key, 'state': 'not_comparable', 'reason': 'reference_output_unavailable'})
            continue
        if b is None:
            results.append({'id': key, 'state': 'failed', 'reason': 'missing_output_view'})
            continue
        sa, ra = _table(a, max_rows)
        sb, rb = _table(b, max_rows)
        ignored_columns=[]
        if spec.get('allow_extra_candidate_columns') is True and set(sa)<=set(sb):
            positions=[sb.index(column) for column in sa]
            ignored_columns=[name for name,kind in sb if (name,kind) not in sa]
            if isinstance(rb,Counter):
                projected=Counter()
                for row,count in rb.items():projected[tuple(row[i] for i in positions)]+=count
                rb=projected
            else:rb=[tuple(row[i] for i in positions) for row in rb]
            sb=sa
        if sa != sb:
            state, reason = 'failed', 'output_schema_mismatch'
        elif not ra and not rb and not (spec.get('allow_empty') is True and spec.get('empty_reason')):
            state, reason = 'not_comparable', 'empty_only_is_not_correctness_evidence'
        elif spec.get('ordered', False) and (isinstance(ra, Counter) or isinstance(rb, Counter)):
            state, reason = 'not_comparable', 'ordered_exact_relation_not_supported'
        elif (ra == rb if spec.get('ordered', False) else Counter(ra) == Counter(rb)):
            state, reason = 'passed', 'typed_results_equal'
        else:
            state, reason = 'failed', 'result_data_mismatch'
        results.append({'id': key, 'state': state, 'reason': reason,
                        'comparison_scope':'reference_required_columns' if spec.get('allow_extra_candidate_columns') is True else 'full_output_schema',
                        'ignored_candidate_columns':ignored_columns,
                        'reference_rows': sum(ra.values()) if isinstance(ra, Counter) else len(ra),
                        'candidate_rows': sum(rb.values()) if isinstance(rb, Counter) else len(rb)})
    passed = sum(r['state'] == 'passed' for r in results)
    uncertain = any(r['state'] == 'not_comparable' for r in results)
    return {'state': 'not_comparable' if uncertain else 'passed' if passed == len(results) else 'failed',
            'score': None if uncertain else 100 * passed / len(results),
            'passed_views': passed, 'total_views': len(results), 'views': results,
            'sql_similarity_used': False, 'human_approved': False}
