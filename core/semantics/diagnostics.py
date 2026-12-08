"""Readonly storage and scoped retrieval diagnostics, without private contents.

Storage/schema/retrieval readiness describe technical checks. Content readiness
requires at least one usable approved rule for the exact supplied context.
"""
from contextlib import closing
from datetime import date
import json
from pathlib import Path
import sqlite3

from .service import SemanticRepository, validate_context, _check_record
from .store import KnowledgeStore


_COLUMNS = {'confirmed_knowledge': {'entry_id', 'version', 'payload', 'record'},
            'knowledge_uses': {'sha256', 'record'}}


def _metadata(record):
    return {key: record[key] for key in ('entry_id', 'version', 'sha256')}


def _matches(record, context):
    when = date.fromisoformat(context['on_date'])
    return (record['term'] in context['terms']
            and all(record[key] == context[key] for key in ('source_id', 'organization', 'schema_sha256'))
            and date.fromisoformat(record['valid_from']) <= when
            and (not record.get('valid_until') or when <= date.fromisoformat(record['valid_until']))
            and set(record['scope']) <= set(context['scope']))


def diagnose_repository(path, context):
    """Inspect an existing store using URI mode=ro; never create tables or uses.

    Approved counts are global latest-version counts, while usable_rule_count
    is the normal retrieval result for the exact source/org/schema/date/scope.
    Proposed/conflicted review candidates contain identity/version/SHA only.
    """
    context = validate_context(context)
    result = dict(schema_version=1, readonly=True, context=context,
        storage_ready=False, schema_ready=False, retrieval_ready=False,
        content_ready=False, approved_content_count=0, usable_rule_count=0,
        requires_curation=True, integrity=None, missing_tables=[], missing_columns={},
        latest_states={}, observation_count=0, entry_version_count=0, use_receipt_count=0,
        retrieval=dict(entry_count=0, conflict_count=0, entries=[]),
        review_candidates=dict(proposed=[], conflicted=[]), reason_codes=[])
    if not Path(path).is_file():
        result['reason_codes'] = ['storage_unavailable']
        return result
    try:
        store = KnowledgeStore(path, readonly=True)
        # Keep this same observer connection alive across core retrieval. A
        # context manager on sqlite3.Connection alone does not close it.
        with closing(store._connect()) as db:
            return _diagnose_connected(path, context, result, db)
    except (OSError, sqlite3.DatabaseError):
        result.update(storage_ready=False, integrity='failed', reason_codes=['sqlite_integrity_failed'])
        return result


def _diagnose_connected(path, context, result, db):
    observed_version = db.execute('PRAGMA data_version').fetchone()[0]
    integrity = [row[0] for row in db.execute('PRAGMA integrity_check')]
    if integrity != ['ok']:
        result.update(integrity='failed', reason_codes=['sqlite_integrity_failed'])
        return result
    result.update(storage_ready=True, integrity='ok')
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    result['missing_tables'] = sorted(set(_COLUMNS) - tables)
    for table, expected in _COLUMNS.items():
        if table in tables:
            actual = {row[1] for row in db.execute('PRAGMA table_info('+table+')')}
            missing = sorted(expected - actual)
            if missing:
                result['missing_columns'][table] = missing
    if 'knowledge_observations' in tables:
        result['observation_count'] = db.execute('SELECT COUNT(*) FROM knowledge_observations').fetchone()[0]
    if result['missing_tables'] or result['missing_columns']:
        result['reason_codes'] = ['schema_incomplete']
        return result
    result['schema_ready'] = True
    result['entry_version_count'] = db.execute('SELECT COUNT(*) FROM confirmed_knowledge').fetchone()[0]
    result['use_receipt_count'] = db.execute('SELECT COUNT(*) FROM knowledge_uses').fetchone()[0]
    rows = db.execute('SELECT k.entry_id,k.version,k.record FROM confirmed_knowledge k '
        'WHERE version=(SELECT MAX(version) FROM confirmed_knowledge v WHERE v.entry_id=k.entry_id) '
        'ORDER BY k.entry_id').fetchall()
    try:
        latest = []
        for entry_id, version, raw in rows:
            record = _check_record(json.loads(raw))
            if record['entry_id'] != entry_id or record['version'] != version:
                raise ValueError('Knowledge record identity changed')
            latest.append(record)
        for record in latest:
            state = record['status']
            result['latest_states'][state] = result['latest_states'].get(state, 0) + 1
            if state in result['review_candidates'] and _matches(record, context):
                result['review_candidates'][state].append(_metadata(record))
        result['approved_content_count'] = result['latest_states'].get('approved', 0)
        snapshot = SemanticRepository(path, readonly=True).retrieve(context, record_use=False)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        result['reason_codes'] = ['knowledge_records_invalid']
        return result
    except (OSError, sqlite3.DatabaseError):
        result['reason_codes'] = ['retrieval_failed']
        return result
    if db.execute('PRAGMA data_version').fetchone()[0] != observed_version:
        result['reason_codes'] = ['concurrent_repository_change']
        return result
    selected = snapshot['entries']
    conflicts = snapshot['conflicts']
    result.update(retrieval_ready=True, usable_rule_count=len(selected), content_ready=bool(selected),
        retrieval=dict(entry_count=len(selected), conflict_count=len(conflicts),
                       entries=[_metadata(record) for record in selected]))
    result['requires_curation'] = (not selected or bool(conflicts)
                                  or any(result['review_candidates'].values()))
    if not selected:
        result['reason_codes'] = (['no_approved_rules'] if not result['approved_content_count'] else
            ['conflicting_approved_rules'] if conflicts else ['approved_rules_outside_context'])
    return result
