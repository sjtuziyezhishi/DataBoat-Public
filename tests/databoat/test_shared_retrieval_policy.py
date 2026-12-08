"""All applications resolve conflicts using the shared atomic field scopes."""
import pytest

from core.semantics import SemanticRepository
from report_agent.knowledge.migration import retrieve_migration_knowledge
from report_agent.requirements.confirmation import _sha


def approved(repo, entry_id, scopes, column):
    row = repo.propose(dict(entry_id=entry_id, term='order', kind='mapping',
        source_id='source', organization='ORG', schema_sha256='a'*64,
        valid_from='2026-01-01', raw_feedback_refs=['synthetic:answer'],
        scope=scopes, content={'column': column}))
    return repo.approve(entry_id, reviewer='synthetic-human', role='it',
                        proposal_sha256=row['sha256'])


@pytest.mark.parametrize('definitions,expected,conflicting', [
    ([('code', ['field:code'], 'Code'), ('amount', ['field:amount'], 'Amount')],
        ['amount', 'code'], []),
    ([('wide-a', ['field:code', 'field:amount'], 'X'),
      ('wide-b', ['field:amount', 'field:other'], 'Y'),
      ('independent', ['field:independent'], 'Z')], ['independent'], ['order']),
    ([('a', ['field:code'], 'X'), ('b', ['field:code'], 'Y')], [], ['order']),
])
def test_legacy_and_core_share_disjoint_overlapping_and_exact_scope_policy(
        tmp_path, definitions, expected, conflicting):
    path = tmp_path / 'shared.sqlite'
    repo = SemanticRepository(path)
    for entry_id, scopes, column in definitions:
        approved(repo, entry_id, scopes, column)
    context = dict(terms=['order'], source_id='source', organization='ORG',
        schema_sha256='a'*64, on_date='2026-11-24',
        scope=sorted({scope for _, scopes, _ in definitions for scope in scopes}))
    shared = repo.retrieve(context, record_use=False)
    legacy = retrieve_migration_knowledge(dict(context, database=str(path)), 'synthetic')
    assert [entry['entry_id'] for entry in shared['entries']] == expected
    assert legacy['entries'] == shared['entries']
    assert legacy['conflicts'] == conflicting
    assert legacy['context'] == context
    assert legacy['sha256'] == _sha({key: legacy[key] for key in ('context', 'entries', 'conflicts')})
    assert [guide['knowledge_entry_id'] for guide in legacy['guides']] == expected
    if expected:
        assert legacy['receipt']['used_at'] == 'migration:synthetic'
        assert legacy['receipt']['input_sha256'] == legacy['sha256']
        assert [entry['entry_id'] for entry in legacy['receipt']['entries']] == expected
    else:
        assert legacy['receipt'] is None
