"""Synthetic tests for shared knowledge; no enterprise approval or DB access."""
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]


def proposal(**changes):
    entry = dict(entry_id='customer-name', term='customer name', kind='mapping',
        source_id='synthetic-source', organization='synthetic-org', schema_sha256='a'*64,
        valid_from='2026-01-01', valid_until='2026-12-31',
        raw_feedback_refs=['synthetic-answer:1'], scope=['field:customer'],
        content={'column': 'CustomerName'})
    entry.update(changes)
    return entry


def context(**changes):
    value = dict(terms=['customer name'], source_id='synthetic-source',
        organization='synthetic-org', schema_sha256='a'*64,
        on_date='2026-06-01', scope=['field:customer'])
    value.update(changes)
    return value


def repository(tmp_path):
    from core.semantics import SemanticRepository
    return SemanticRepository(tmp_path/'knowledge.sqlite')


def approved(repo, **changes):
    row = repo.propose(proposal(**changes))
    return repo.approve(row['entry_id'], reviewer='synthetic-human', role='finance',
                        proposal_sha256=row['sha256'])


def test_core_owns_actual_store_and_legacy_import_is_same_class():
    from core.semantics import KnowledgeStore
    from report_agent.knowledge.store import KnowledgeStore as LegacyStore
    assert KnowledgeStore is LegacyStore
    assert KnowledgeStore.__module__ == 'core.semantics.store'


def test_proposal_requires_explicit_human_transition_and_preserves_provenance(tmp_path):
    repo = repository(tmp_path)
    proposed = repo.propose(proposal())
    assert proposed['status'] == 'proposed'
    assert repo.retrieve(context())['entries'] == []
    saved = repo.approve(proposed['entry_id'], reviewer='synthetic-human', role='it',
                         proposal_sha256=proposed['sha256'])
    assert (saved['version'], saved['status']) == (2, 'approved')
    assert saved['raw_feedback_refs'] == proposed['raw_feedback_refs']
    assert saved['content'] == proposed['content']
    assert saved['transition']['previous_sha256'] == proposed['sha256']
    assert saved['transition']['action'] == 'approve'
    assert repository(tmp_path).history(saved['entry_id']) == [proposed, saved]
    used = repo.retrieve(context(), used_at='synthetic-html', input_sha256='b'*64)
    assert used['entries'] == [saved]
    assert used['receipt']['entries'] == [dict(entry_id=saved['entry_id'], version=2,
                                              sha256=saved['sha256'])]


@pytest.mark.parametrize('changes', [dict(source_id='other'), dict(organization='other'),
    dict(schema_sha256='b'*64), dict(scope=['field:other']), dict(on_date='2027-01-01'),
    dict(terms=['other'])])
def test_retrieval_filters_trusted_exact_context(tmp_path, changes):
    repo = repository(tmp_path)
    approved(repo)
    assert repo.retrieve(context(**changes))['entries'] == []


def test_revocation_is_append_only_and_blocks_reuse(tmp_path):
    repo = repository(tmp_path)
    active = approved(repo)
    used = repo.retrieve(context())
    revoked = repo.revoke(active['entry_id'], reviewer='synthetic-human', role='finance',
                          reason='Scope withdrawn', entry_sha256=active['sha256'])
    assert (revoked['status'], revoked['version']) == ('revoked', 3)
    assert revoked['transition']['previous_sha256'] == active['sha256']
    assert len(repo.history(active['entry_id'])) == 3
    assert repository(tmp_path).retrieve(context())['entries'] == []
    with sqlite3.connect(repo.store.path) as db:
        receipt = json.loads(db.execute('SELECT record FROM knowledge_uses WHERE sha256=?',
                                        (used['receipt']['sha256'],)).fetchone()[0])
    assert receipt == used['receipt']


def test_conflicting_entries_are_not_silently_selected(tmp_path):
    repo = repository(tmp_path)
    approved(repo)
    approved(repo, entry_id='other-name', content={'column': 'DifferentName'})
    result = repo.retrieve(context())
    assert result['entries'] == []
    assert result['conflicts'][0]['entry_ids'] == ['customer-name', 'other-name']
    assert result['receipt'] is None


def test_disjoint_scopes_do_not_conflict(tmp_path):
    repo = repository(tmp_path)
    approved(repo)
    approved(repo, entry_id='other-name', scope=['field:other'], content={'column': 'DifferentName'})
    result = repo.retrieve(context(scope=['field:customer', 'field:other']))
    assert len(result['entries']) == 2
    assert result['conflicts'] == []


@pytest.mark.parametrize('changes', [dict(status='approved'), dict(source_id=''),
    dict(organization=''), dict(schema_sha256='not-a-hash'), dict(scope=[]),
    dict(raw_feedback_refs=[]), dict(valid_from='2026-02-30'),
    dict(valid_until='2025-01-01'), dict(content={}), dict(content={'n': float('nan')}),
    dict(content={'x': 'a'*70000}), dict(extra='unrecognized')])
def test_proposals_reject_unscoped_unbounded_or_implicit_approval(tmp_path, changes):
    repo = repository(tmp_path)
    with pytest.raises(ValueError):
        repo.propose(proposal(**changes))
    assert repo.history('customer-name') == []


def test_approval_rejects_stale_proposal_nonhuman_role_and_repeat(tmp_path):
    repo = repository(tmp_path)
    row = repo.propose(proposal())
    with pytest.raises(ValueError):
        repo.approve(row['entry_id'], reviewer='synthetic-human', role='model')
    newer = repo.propose(proposal(content={'column': 'NewName'}))
    with pytest.raises(ValueError):
        repo.approve(row['entry_id'], reviewer='synthetic-human', role='it',
                     proposal_sha256=row['sha256'])
    repo.approve(newer['entry_id'], reviewer='synthetic-human', role='it',
                 proposal_sha256=newer['sha256'])
    with pytest.raises(ValueError):
        repo.approve(newer['entry_id'], reviewer='synthetic-human', role='it')


@pytest.mark.parametrize('changes', [dict(scope=[]), dict(terms=[]), dict(terms=['x']*21),
    dict(source_id=''), dict(on_date='bad'), dict(extra='untrusted')])
def test_retrieval_context_is_strict(tmp_path, changes):
    with pytest.raises(ValueError):
        repository(tmp_path).retrieve(context(**changes))


def test_corrupted_stored_entry_is_rejected(tmp_path):
    repo = repository(tmp_path)
    row = approved(repo)
    with sqlite3.connect(repo.store.path) as db:
        altered = {**row, 'content': {'column': 'Tampered'}}
        db.execute('UPDATE confirmed_knowledge SET record=? WHERE entry_id=? AND version=?',
                   (json.dumps(altered), row['entry_id'], row['version']))
    with pytest.raises(ValueError, match='fingerprint'):
        repo.retrieve(context())


def test_cli_lifecycle_reopens_same_private_database(tmp_path):
    db = tmp_path/'private.sqlite'
    entry = tmp_path/'entry.json'
    entry.write_text(json.dumps(proposal()), encoding='utf8')
    trusted = tmp_path/'context.json'
    trusted.write_text(json.dumps(context()), encoding='utf8')

    def run(*args):
        result = subprocess.run([sys.executable, '-m', 'core.semantics', '--db', str(db), *args],
                                cwd=ROOT, capture_output=True, text=True, encoding='utf8')
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    row = run('propose', '--entry', str(entry))
    assert row['status'] == 'proposed'
    assert run('retrieve', '--context', str(trusted))['entries'] == []
    active = run('approve', '--entry-id', row['entry_id'], '--reviewer', 'synthetic-human',
                 '--role', 'it', '--proposal-sha256', row['sha256'])
    assert run('retrieve', '--context', str(trusted))['entries'] == [active]
    revoked = run('revoke', '--entry-id', row['entry_id'], '--reviewer', 'synthetic-human',
                  '--role', 'finance', '--reason', 'Withdrawal')
    assert revoked['status'] == 'revoked'
    assert len(run('history', '--entry-id', row['entry_id'])) == 3
    assert run('retrieve', '--context', str(trusted))['entries'] == []


def test_cli_rejects_nonfinite_json_without_creating_entry(tmp_path):
    entry = tmp_path/'bad.json'
    entry.write_text(json.dumps(proposal(content={'n': float('inf')})), encoding='utf8')
    result = subprocess.run([sys.executable, '-m', 'core.semantics', '--db', str(tmp_path/'db'),
                             'propose', '--entry', str(entry)], cwd=ROOT,
                            capture_output=True, text=True, encoding='utf8')
    assert result.returncode != 0
    assert 'finite' in result.stderr.lower()


def test_unapproved_or_not_yet_valid_replacement_cannot_hide_approved_knowledge(tmp_path):
    repo = repository(tmp_path)
    original = approved(repo)
    replacement = repo.propose(proposal(entry_id='replacement', supersedes=original['entry_id'],
                                        valid_from='2026-07-01'))
    assert repo.retrieve(context())['entries'] == [original]
    repo.approve(replacement['entry_id'], reviewer='synthetic-human', role='finance')
    assert repo.retrieve(context())['entries'] == [original]
    later = repo.retrieve(context(on_date='2026-07-02'))
    assert [row['entry_id'] for row in later['entries']] == ['replacement']


def test_legacy_cross_context_replacement_cannot_remove_other_context_knowledge(tmp_path):
    repo = repository(tmp_path)
    original = approved(repo)
    repo.store.put(proposal(entry_id='replacement', supersedes=original['entry_id'],
        organization='another-org', status='approved', reviewer='legacy-human', role='it', version=1))
    assert repo.retrieve(context())['entries'] == [original]


def test_service_cannot_propose_supersession_across_contexts(tmp_path):
    repo = repository(tmp_path)
    original = approved(repo)
    with pytest.raises(ValueError, match='supersed'):
        repo.propose(proposal(entry_id='replacement', supersedes=original['entry_id'],
                              organization='another-org'))
