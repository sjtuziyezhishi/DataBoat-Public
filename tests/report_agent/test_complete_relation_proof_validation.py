"""Malformed paging proofs cannot turn incomplete transport into a field score."""
from copy import deepcopy

import pytest
import sqlglot

from report_agent.evaluation import complete_relation as cr


def collected():
    tag = '11'
    key = (str(len(tag.encode('utf-16le'))) + ':' + tag).encode('utf-16le').hex().upper()
    return cr.collect_complete_relation(sqlglot.parse_one('SELECT id FROM dbo.items', read='tsql'),
        [{'name': 'id', 'type': 'integer'}],
        lambda query, limit: [{cr.KEY: key, cr.COUNT: '1'}],
        page_rows=2, max_pages=1, expected_total=1)


def test_authentic_short_terminal_page_remains_accepted():
    _, rows, _ = cr.exact_relation_counters(collected())
    assert sum(rows.values()) == 1


@pytest.mark.parametrize('mutation', ['full_terminal_page', 'boolean_total',
    'boolean_distinct', 'association_not_preserved', 'hash_comparison',
    'missing_association', 'missing_hash_policy'])
def test_impossible_or_incompatible_completion_proof_is_rejected(mutation):
    table = deepcopy(collected())
    proof = table['complete_relation']
    if mutation == 'full_terminal_page':
        proof['page_rows'] = 1
    elif mutation == 'boolean_total':
        proof['exact_row_count'] = True
    elif mutation == 'boolean_distinct':
        proof['distinct_encoded_rows'] = True
    elif mutation == 'association_not_preserved':
        proof['row_association_preserved'] = False
    elif mutation == 'hash_comparison':
        proof['hash_equality_used'] = True
    elif mutation == 'missing_association':
        proof.pop('row_association_preserved')
    else:
        proof.pop('hash_equality_used')
    with pytest.raises(ValueError, match='complete relation'):
        cr.exact_relation_counters(table)
