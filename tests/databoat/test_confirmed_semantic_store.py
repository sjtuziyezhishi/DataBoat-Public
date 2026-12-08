"""Synthetic atomic semantic versions and explicit alias boundaries; offline only."""
import json
import sqlite3

import pytest

from core.semantics import KnowledgeStore, SemanticRepository


def entry(**changes):
    value = dict(entry_id='synthetic-rule', version=1, term='Canonical Amount', kind='term',
        reviewer='SYSTEM_TEST', role='finance', status='approved', source_id='synthetic-source',
        organization='synthetic-org', schema_sha256='a'*64, valid_from='2026-01-01',
        valid_until='2026-12-31', raw_feedback_refs=['synthetic:answer:1'], scope=['field:amount'],
        content={'definition': 'Keep negative amounts', 'aliases': ['Amount', '金额']})
    value.update(changes)
    return value


def context(**changes):
    value = dict(terms=['amount'], source_id='synthetic-source', organization='synthetic-org',
        schema_sha256='a'*64, on_date='2026-06-01', scope=['field:amount'])
    value.update(changes)
    return value


def retrieve(store, term='amount', **changes):
    args = context(**changes)
    args.pop('scope')
    args.pop('terms')
    return store.retrieve(term=term, **args)


def rows(store):
    with sqlite3.connect(store.path) as db:
        return db.execute('SELECT * FROM confirmed_knowledge ORDER BY entry_id,version').fetchall()


def test_put_many_appends_versions_and_identical_replay_adds_zero(tmp_path):
    store = KnowledgeStore(tmp_path/'knowledge.sqlite')
    values = [entry(status='proposed'), entry(version=2), entry(entry_id='other')]
    saved = store.put_many(values)
    assert [r['version'] for r in saved] == [1, 2, 1]
    assert store.history('synthetic-rule') == saved[:2]
    before = rows(store)
    assert store.put_many(values) == saved
    assert rows(store) == before
    assert store.put(saved[1]) == saved[1]


def test_put_many_validates_entire_list_before_opening_write_transaction(tmp_path, monkeypatch):
    store = KnowledgeStore(tmp_path/'knowledge.sqlite')
    def must_not_connect():
        raise AssertionError('Validation must finish before a write connection opens')
    monkeypatch.setattr(store, '_connect', must_not_connect)
    with pytest.raises(ValueError, match='role'):
        store.put_many([entry(), entry(entry_id='late-invalid', role='model')])


@pytest.mark.parametrize('late', [entry(content={'definition': 'Changed payload'}),
    entry(version=2, entry_id='existing', content={'definition': 'Stored version collision'}),
    entry(version=1, entry_id='existing', content={'definition': 'Collision'}),
    entry(version=1, entry_id='existing')])
def test_put_many_late_collision_or_nonincreasing_version_rolls_back_all(tmp_path, late):
    store = KnowledgeStore(tmp_path/'knowledge.sqlite')
    store.put(entry(entry_id='existing', version=2))
    before = rows(store)
    with pytest.raises(ValueError, match='immutable|increase'):
        store.put_many([entry(), late])
    assert rows(store) == before
    assert store.history('synthetic-rule') == []


def test_put_many_readonly_rejects_even_empty_batch(tmp_path):
    store = KnowledgeStore(tmp_path/'knowledge.sqlite')
    store.put(entry())
    reader = KnowledgeStore(store.path, readonly=True)
    before = rows(store)
    for values in ([], [entry(entry_id='new')]):
        with pytest.raises(PermissionError, match='readonly'):
            reader.put_many(values)
    assert rows(store) == before


def test_put_many_pins_latest_heads_and_original_observation_text(tmp_path):
    store = KnowledgeStore(tmp_path/'knowledge.sqlite')
    prior = store.put(entry())
    original = '{ "sha256": "'+'b'*64+'", "status": "observed" }'
    with sqlite3.connect(store.path) as db:
        db.execute('CREATE TABLE knowledge_observations (sha256 TEXT PRIMARY KEY, record TEXT NOT NULL)')
        db.execute('INSERT INTO knowledge_observations VALUES (?,?)', ('b'*64, original))
    saved = store.put_many([entry(version=2)],
        expected_heads={'synthetic-rule': prior['sha256'], 'new': None},
        observation_pins={'b'*64: original})
    before = rows(store)
    with pytest.raises(ValueError, match='head'):
        store.put_many([entry(entry_id='new')], expected_heads={'synthetic-rule': prior['sha256']})
    with pytest.raises(ValueError, match='head'):
        store.put_many([entry(entry_id='new')], expected_heads={'synthetic-rule': None})
    with pytest.raises(ValueError, match='observation'):
        store.put_many([entry(entry_id='new')], observation_pins={'b'*64: json.dumps(json.loads(original))})
    with pytest.raises(ValueError, match='observation'):
        store.put_many([entry(entry_id='new')], observation_pins={'c'*64: original})
    assert store.history('synthetic-rule')[-1] == saved[0]
    assert rows(store) == before


def test_put_many_missing_observation_table_fails_without_appending(tmp_path):
    store = KnowledgeStore(tmp_path/'knowledge.sqlite')
    with pytest.raises(ValueError, match='observation'):
        store.put_many([entry()], observation_pins={'b'*64: '{}'})
    assert rows(store) == []


@pytest.mark.parametrize('term', ['amount', ' AMOUNT ', 'Ａｍｏｕｎｔ', ' 金额 '])
def test_explicit_alias_matches_only_normalized_exact_name(tmp_path, term):
    store = KnowledgeStore(tmp_path/'knowledge.sqlite')
    saved = store.put(entry())
    assert retrieve(store, term) == [saved]


@pytest.mark.parametrize('term', ['amount total', 'amo', 'unknown alias', 'canonical amount', ' Canonical Amount '])
def test_alias_does_not_fuzzily_match_or_change_canonical_exact_rule(tmp_path, term):
    store = KnowledgeStore(tmp_path/'knowledge.sqlite')
    saved = store.put(entry())
    assert retrieve(store, term) == []
    assert retrieve(store, 'Canonical Amount') == [saved]


@pytest.mark.parametrize('changes', [dict(source_id='other'), dict(organization='other'),
    dict(schema_sha256='b'*64), dict(on_date='2025-12-31'), dict(on_date='2027-01-01'),
    dict(scope=['field:other']), dict(terms=['not declared'])])
def test_alias_does_not_broaden_retrieval_context(tmp_path, changes):
    repo = SemanticRepository(tmp_path/'knowledge.sqlite')
    repo.store.put(entry())
    assert repo.retrieve(context(**changes), record_use=False)['entries'] == []


@pytest.mark.parametrize('status', ['proposed', 'conflicted', 'rejected', 'revoked', 'superseded'])
def test_alias_never_reuses_unapproved_latest_version(tmp_path, status):
    repo = SemanticRepository(tmp_path/'knowledge.sqlite')
    active = repo.store.put(entry())
    repo.store.put(entry(version=2, status=status))
    assert repo.retrieve(context(), record_use=False)['entries'] == []
    assert repo.history(active['entry_id'])[0] == active


def test_alias_readonly_dry_retrieval_leaves_database_unchanged(tmp_path):
    repo = SemanticRepository(tmp_path/'knowledge.sqlite')
    saved = repo.store.put(entry())
    before = rows(repo.store)
    reader = SemanticRepository(repo.store.path, readonly=True)
    result = reader.retrieve(context(), record_use=False)
    assert result['entries'] == [saved]
    assert result['receipt'] is None
    assert rows(repo.store) == before


@pytest.mark.parametrize('content', [dict(aliases='amount'), dict(aliases=[]),
    dict(aliases=['']), dict(aliases=[7]), dict(aliases=['x'*501]), dict(aliases=['x']*21),
    dict(concept_id=''), dict(concept_id=7), dict(concept_id='x'*501)])
def test_alias_and_concept_metadata_are_explicit_bounded_strings(tmp_path, content):
    repo = SemanticRepository(tmp_path/'knowledge.sqlite')
    with pytest.raises(ValueError, match='alias|concept'):
        repo.store.put(entry(content=content))
    value = entry(content=content, status='proposed')
    with pytest.raises(ValueError, match='alias|concept'):
        repo.propose(value)
    assert rows(repo.store) == []


def test_shared_query_alias_blocks_different_canonical_terms_with_overlapping_scope(tmp_path):
    repo = SemanticRepository(tmp_path/'knowledge.sqlite')
    repo.store.put(entry())
    repo.store.put(entry(entry_id='other', term='Distinct Canonical',
        content={'definition': 'Discard negative amounts', 'aliases': ['ＡＭＯＵＮＴ']}))
    result = repo.retrieve(context())
    assert result['entries'] == []
    assert result['conflicts'][0]['entry_ids'] == ['other', 'synthetic-rule']
    assert result['receipt'] is None


def test_same_concept_blocks_conflicting_canonical_terms_even_from_separate_queries(tmp_path):
    repo = SemanticRepository(tmp_path/'knowledge.sqlite')
    repo.store.put(entry(content={'concept_id': 'synthetic.amount', 'definition': 'Keep negatives', 'aliases': ['amount']}))
    repo.store.put(entry(entry_id='other', term='Distinct Canonical',
        content={'concept_id': 'synthetic.amount', 'definition': 'Discard negatives', 'aliases': ['total']}))
    result = repo.retrieve(context(terms=['amount', 'total']))
    assert result['entries'] == []
    assert result['conflicts'][0]['entry_ids'] == ['other', 'synthetic-rule']


@pytest.mark.parametrize('changes', [dict(scope=['field:other']), dict(kind='formula')])
def test_alias_overlap_permits_independent_scope_or_kind(tmp_path, changes):
    repo = SemanticRepository(tmp_path/'knowledge.sqlite')
    repo.store.put(entry())
    repo.store.put(entry(entry_id='other', term='Distinct Canonical',
        content={'definition': 'Different meaning', 'aliases': ['amount']}, **changes))
    result = repo.retrieve(context(scope=['field:amount', 'field:other']), record_use=False)
    assert len(result['entries']) == 2
    assert result['conflicts'] == []


def test_alias_supersession_cannot_hide_different_canonical_rule(tmp_path):
    repo = SemanticRepository(tmp_path/'knowledge.sqlite')
    repo.store.put(entry())
    repo.store.put(entry(entry_id='other', term='Distinct Canonical', supersedes='synthetic-rule',
        content={'definition': 'Discard negative amounts', 'aliases': ['amount']}))
    result = repo.retrieve(context(), record_use=False)
    assert result['entries'] == []
    assert result['conflicts']


def test_replacement_without_old_alias_does_not_resurrect_superseded_rule(tmp_path):
    repo = SemanticRepository(tmp_path/'knowledge.sqlite')
    repo.store.put(entry())
    replacement = repo.store.put(entry(entry_id='replacement', supersedes='synthetic-rule',
        content={'definition': 'New definition', 'aliases': ['total']}))
    assert repo.retrieve(context(), record_use=False)['entries'] == []
    assert repo.retrieve(context(terms=['total']), record_use=False)['entries'] == [replacement]


def test_put_many_uses_one_transaction_and_preserves_unrelated_tables(tmp_path, monkeypatch):
    store = KnowledgeStore(tmp_path/'knowledge.sqlite')
    with sqlite3.connect(store.path) as db:
        db.execute('CREATE TABLE unrelated (value TEXT)')
        db.execute('INSERT INTO unrelated VALUES (?)', ('original',))
    statements = []
    connect = store._connect
    def traced_connect():
        db = connect()
        db.set_trace_callback(statements.append)
        return db
    monkeypatch.setattr(store, '_connect', traced_connect)
    store.put_many([entry(), entry(version=2)])
    assert sum(sql == 'BEGIN IMMEDIATE' for sql in statements) == 1
    assert sum(sql == 'COMMIT' for sql in statements) == 1
    with sqlite3.connect(store.path) as db:
        assert db.execute('SELECT * FROM unrelated').fetchall() == [('original',)]
