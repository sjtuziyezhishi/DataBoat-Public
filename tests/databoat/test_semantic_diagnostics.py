"""Synthetic readonly audits; diagnostics never promote observations to rules."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import sqlite3

import pytest

from core.semantics import KnowledgeStore, SemanticRepository
from core.semantics.validation import fingerprint


def context(**changes):
    value = dict(terms=['order'], source_id='source', organization='ORG',
                 schema_sha256='a'*64, on_date='2026-11-24', scope=['field:code'])
    value.update(changes)
    return value


def entry(**changes):
    value = dict(entry_id='code', version=1, term='order', kind='mapping', role='it',
        reviewer='synthetic-human', status='approved', source_id='source', organization='ORG',
        schema_sha256='a'*64, valid_from='2026-01-01', valid_until='2026-12-31',
        raw_feedback_refs=['synthetic:feedback'], scope=['field:code'],
        content={'column': 'NEVER_PRINT_PRIVATE_CONTENT'})
    value.update(changes)
    return value


def diagnose(path, request=None):
    assert importlib.util.find_spec('core.semantics.diagnostics'), 'readonly diagnostics are missing'
    from core.semantics.diagnostics import diagnose_repository
    return diagnose_repository(path, context() if request is None else request)


def metadata(record):
    return {key: record[key] for key in ('entry_id', 'version', 'sha256')}


def test_readonly_missing_path_does_not_create_file_or_directory(tmp_path):
    missing = tmp_path/'absent'/'knowledge.sqlite'
    with pytest.raises((FileNotFoundError, sqlite3.OperationalError)):
        KnowledgeStore(missing, readonly=True)
    assert not missing.parent.exists()


def test_readonly_initialization_does_not_add_tables(tmp_path):
    path = tmp_path/'observations.sqlite'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE knowledge_observations (sha256 TEXT, record TEXT)')
    before = path.read_bytes()
    KnowledgeStore(path, readonly=True)
    SemanticRepository(path, readonly=True)
    assert path.read_bytes() == before
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [('knowledge_observations',)]


def test_readonly_history_and_retrieval_use_real_uri_ro_connections(tmp_path, monkeypatch):
    path = tmp_path/'只读 # sample.sqlite'
    saved = KnowledgeStore(path).put(entry())
    before = path.read_bytes()
    connect = sqlite3.connect
    calls = []
    def capture(database, *args, **kwargs):
        calls.append((database, kwargs))
        return connect(database, *args, **kwargs)
    monkeypatch.setattr(sqlite3, 'connect', capture)
    store = KnowledgeStore(path, readonly=True)
    assert store.history('code') == [saved]
    assert store.retrieve('order', 'source', 'ORG', 'a'*64, '2026-11-24') == [saved]
    with store._connect() as db:
        with pytest.raises(sqlite3.OperationalError, match='readonly'):
            db.execute('CREATE TABLE forbidden (value TEXT)')
    assert calls and all(database.startswith('file:') and 'mode=ro' in database
                         and options.get('uri') is True for database, options in calls)
    assert path.read_bytes() == before


def test_readonly_write_methods_fail_before_validation_or_use_receipt(tmp_path):
    path = tmp_path/'knowledge.sqlite'
    saved = KnowledgeStore(path).put(entry())
    before = path.read_bytes()
    store = KnowledgeStore(path, readonly=True)
    for operation in (lambda: store.put({}),
                      lambda: store.record_use([], '', [], 'invalid'),
                      lambda: store.record_use([saved], 'diagnostic', ['field:code'], 'b'*64)):
        with pytest.raises(PermissionError, match='readonly|read-only'):
            operation()
    assert path.read_bytes() == before


def test_readonly_repository_can_dry_retrieve_and_refuses_receipt_writes(tmp_path):
    path = tmp_path/'knowledge.sqlite'
    saved = KnowledgeStore(path).put(entry())
    before = path.read_bytes()
    repo = SemanticRepository(path, readonly=True)
    assert repo.history('code') == [saved]
    result = repo.retrieve(context(), record_use=False)
    assert result['entries'] == [saved] and result['receipt'] is None
    with pytest.raises(PermissionError):
        repo.retrieve(context())
    assert path.read_bytes() == before


def test_diagnose_observed_proposed_and_conflicted_is_not_content_ready(tmp_path):
    path = tmp_path/'knowledge.sqlite'
    store = KnowledgeStore(path)
    proposed = store.put(entry(entry_id='proposal', status='proposed'))
    store.put(entry(entry_id='questionable-date', status='proposed'))
    conflicted = store.put(entry(entry_id='questionable-date', version=2, status='conflicted'))
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE knowledge_observations (sha256 TEXT PRIMARY KEY, record TEXT NOT NULL)')
        db.executemany('INSERT INTO knowledge_observations VALUES (?, ?)',
                       [(str(i), json.dumps({'status': 'observed', 'content': 'NEVER_PRINT_OBSERVATION'})) for i in range(42)])
    before = path.read_bytes()
    result = diagnose(path)
    assert result['storage_ready'] and result['schema_ready'] and result['retrieval_ready']
    assert result['context'] == context()
    assert result['latest_states'] == {'proposed': 1, 'conflicted': 1}
    assert result['observation_count'] == 42
    assert result['approved_content_count'] == result['usable_rule_count'] == 0
    assert result['content_ready'] is False and result['requires_curation'] is True
    assert result['reason_codes'] == ['no_approved_rules']
    assert result['review_candidates'] == {'proposed': [metadata(proposed)], 'conflicted': [metadata(conflicted)]}
    encoded = json.dumps(result)
    assert 'NEVER_PRINT' not in encoded and 'content' not in result['review_candidates']['proposed'][0]
    assert path.read_bytes() == before


@pytest.mark.parametrize('changes', [dict(source_id='other'), dict(organization='other'),
    dict(schema_sha256='b'*64), dict(terms=['other']), dict(scope=['field:other']),
    dict(on_date='2027-01-01')])
def test_diagnose_approved_rules_outside_exact_context(tmp_path, changes):
    path = tmp_path/'knowledge.sqlite'
    KnowledgeStore(path).put(entry())
    requested = context(**changes)
    before = path.read_bytes()
    result = diagnose(path, requested)
    assert result['context'] == requested
    assert result['approved_content_count'] == 1 and result['usable_rule_count'] == 0
    assert result['reason_codes'] == ['approved_rules_outside_context']
    assert result['content_ready'] is False and result['requires_curation'] is True
    assert path.read_bytes() == before


def test_diagnose_conflicting_approved_rules_reports_counts_without_contents(tmp_path):
    path = tmp_path/'knowledge.sqlite'
    store = KnowledgeStore(path)
    store.put(entry())
    store.put(entry(entry_id='alternative', content={'column': 'ANOTHER_PRIVATE_VALUE'}))
    before = path.read_bytes()
    result = diagnose(path)
    assert result['approved_content_count'] == 2 and result['usable_rule_count'] == 0
    assert result['retrieval']['entry_count'] == 0 and result['retrieval']['conflict_count'] == 1
    assert result['reason_codes'] == ['conflicting_approved_rules']
    assert result['content_ready'] is False and result['requires_curation'] is True
    assert 'PRIVATE' not in json.dumps(result)
    assert path.read_bytes() == before


def test_diagnose_usable_rule_does_not_write_receipt_or_reveal_content(tmp_path):
    path = tmp_path/'knowledge.sqlite'
    store = KnowledgeStore(path)
    saved = store.put(entry())
    store.record_use([saved], 'existing-receipt', ['field:code'], 'b'*64)
    before = path.read_bytes()
    result = diagnose(path)
    assert result['content_ready'] is True and result['requires_curation'] is False
    assert result['usable_rule_count'] == 1 and result['approved_content_count'] == 1
    assert result['retrieval'] == dict(entry_count=1, conflict_count=0, entries=[metadata(saved)])
    assert result['use_receipt_count'] == 1 and result['reason_codes'] == []
    assert 'NEVER_PRINT' not in json.dumps(result)
    assert path.read_bytes() == before


def test_diagnose_missing_database_does_not_create_parent(tmp_path):
    missing = tmp_path/'absent'/'knowledge.sqlite'
    result = diagnose(missing)
    assert not result['storage_ready'] and not result['schema_ready'] and not result['retrieval_ready']
    assert result['reason_codes'] == ['storage_unavailable']
    assert not missing.parent.exists()


@pytest.mark.parametrize('definition,missing_tables,missing_columns', [
    ('CREATE TABLE knowledge_observations (sha256 TEXT, record TEXT)',
     ['confirmed_knowledge', 'knowledge_uses'], {}),
    ('CREATE TABLE confirmed_knowledge (entry_id TEXT, version INTEGER)',
     ['knowledge_uses'], {'confirmed_knowledge': ['payload', 'record']}),
])
def test_diagnose_missing_schema_is_reported_without_auto_initialization(
        tmp_path, definition, missing_tables, missing_columns):
    path = tmp_path/'incomplete.sqlite'
    with sqlite3.connect(path) as db:
        db.execute(definition)
    before = path.read_bytes()
    result = diagnose(path)
    assert result['storage_ready'] and not result['schema_ready'] and not result['retrieval_ready']
    assert result['missing_tables'] == missing_tables
    assert result['missing_columns'] == missing_columns
    assert result['reason_codes'] == ['schema_incomplete']
    assert path.read_bytes() == before


def test_diagnose_corrupt_sqlite_or_entry_reports_failure_without_echoing_data(tmp_path):
    corrupt = tmp_path/'corrupt.sqlite'
    corrupt.write_bytes(b'not a sqlite database NEVER_PRINT')
    before = corrupt.read_bytes()
    result = diagnose(corrupt)
    assert not result['storage_ready'] and result['reason_codes'] == ['sqlite_integrity_failed']
    assert corrupt.read_bytes() == before
    path = tmp_path/'tampered.sqlite'
    saved = KnowledgeStore(path).put(entry())
    altered = dict(saved, content={'column': 'NEVER_PRINT_TAMPERED'})
    with sqlite3.connect(path) as db:
        db.execute('UPDATE confirmed_knowledge SET record=?', (json.dumps(altered),))
    before = path.read_bytes()
    result = diagnose(path)
    assert result['storage_ready'] and result['schema_ready'] and not result['retrieval_ready']
    assert result['reason_codes'] == ['knowledge_records_invalid']
    assert result['content_ready'] is False and 'NEVER_PRINT' not in json.dumps(result)
    assert path.read_bytes() == before


def test_diagnose_rejects_incomplete_context_before_accessing_storage(tmp_path):
    missing = tmp_path/'must-not-exist.sqlite'
    with pytest.raises(ValueError, match='context'):
        diagnose(missing, {'terms': ['order']})
    assert not missing.exists()


def test_cli_diagnose_never_initializes_default_repository(tmp_path, monkeypatch, capsys):
    from core.semantics import __main__
    path = tmp_path/'observations.sqlite'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE knowledge_observations (sha256 TEXT, record TEXT)')
    context_path = tmp_path/'context.json'
    context_path.write_text(json.dumps(context()), encoding='utf8')
    before = path.read_bytes()
    def forbidden(*args, **kwargs):
        pytest.fail('diagnose must not initialize the default writable repository')
    monkeypatch.setattr(__main__, 'SemanticRepository', forbidden)
    assert __main__.main(['--db', str(path), 'diagnose', '--context', str(context_path)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['schema_ready'] is False and result['usable_rule_count'] == 0
    assert path.read_bytes() == before


@pytest.mark.parametrize('transition', ['approve', 'revoke'])
def test_diagnose_detects_approval_changes_between_counts_and_retrieval(tmp_path, monkeypatch, transition):
    path = tmp_path/'knowledge.sqlite'
    saved = KnowledgeStore(path).put(entry(status='proposed' if transition == 'approve' else 'approved'))
    retrieve = SemanticRepository.retrieve
    calls = []
    def interleaved(self, request, **options):
        calls.append(transition)
        writer = SemanticRepository(path)
        if transition == 'approve':
            writer.approve('code', reviewer='synthetic-human', role='it', proposal_sha256=saved['sha256'])
        else:
            writer.revoke('code', reviewer='synthetic-human', role='it', reason='Synthetic concurrent withdrawal',
                          entry_sha256=saved['sha256'])
        return retrieve(self, request, **options)
    monkeypatch.setattr(SemanticRepository, 'retrieve', interleaved)
    result = diagnose(path)
    assert calls == [transition]
    assert result['reason_codes'] == ['concurrent_repository_change']
    assert result['retrieval_ready'] is False and result['content_ready'] is False
    assert result['usable_rule_count'] == 0 and result['requires_curation'] is True
    assert result['retrieval'] == dict(entry_count=0, conflict_count=0, entries=[])


def test_history_cli_missing_schema_remains_readonly_and_reports_diagnosis_hint(tmp_path, capsys):
    from core.semantics import __main__
    path = tmp_path/'observations.sqlite'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE knowledge_observations (sha256 TEXT, record TEXT)')
    before = path.read_bytes()
    with pytest.raises(SystemExit) as exc:
        __main__.main(['--db', str(path), 'history', '--entry-id', 'legacy'])
    assert exc.value.code == 2
    assert 'diagnose' in capsys.readouterr().err
    assert path.read_bytes() == before
