"""Version-bound summaries of observed report completeness, never approval."""
from copy import deepcopy
import re


def summarize_delivery_checks(state: dict, counts: dict) -> dict:
    """Validate an observation manifest before displaying it as current.

    The caller must obtain the candidate and SQL hashes from the actual delivery.
    This validates manifest consistency, not database provenance or business rules.
    """
    sha = state.get('candidate_sha256')
    if (not isinstance(sha, str) or not re.fullmatch('[a-f0-9]{64}', sha)
            or counts.get('candidate_sha256') != sha):
        raise ValueError('Completeness observations belong to another candidate')
    available = [d for d in state['datasets'] if d['current_state'] == 'query_attached']
    expected = {f"dataset-{d['ordinal']:03}": d['sql_sha256'] for d in available}
    if len(expected) != len(available):
        raise ValueError('Duplicate current dataset identities')
    rows = counts.get('results', [])
    if (not isinstance(rows, list) or len(rows) != len(expected)
            or len({r.get('dataset') for r in rows}) != len(rows)):
        raise ValueError('Incomplete or duplicate completeness observations')
    untruncated = 0
    observed = []
    for row in rows:
        identity, n, limit = row.get('dataset'), row.get('full_rows'), row.get('limit')
        if identity not in expected or row.get('sql_sha256') != expected[identity]:
            raise ValueError('Observed SQL does not match current delivery')
        if (type(n) is not int or n < 0 or type(limit) is not int or limit <= 0
                or type(row.get('would_truncate')) is not bool
                or row['would_truncate'] != (n > limit)):
            raise ValueError('Invalid completeness measurement')
        date = row.get('collected_at')
        if not isinstance(date, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', date):
            raise ValueError('Missing observation time')
        observed.append(date)
        untruncated += int(n <= limit)
    return {
        'candidate_sha256': sha,
        'checked_sources': len(rows),
        'untruncated_sources': untruncated,
        'truncated_sources': len(rows) - untruncated,
        'observed_at': max(observed, default=''),
        'parameters': deepcopy(counts.get('parameters', {})),
        'business_approval': False,
    }
