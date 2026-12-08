"""Append-only, candidate-bound human confirmations (local SQLite only)."""
import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _sha(value):
    return hashlib.sha256(_json(value).encode('utf-8')).hexdigest()


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{name} must be a nonempty string')


def _fingerprint(value):
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value):
        raise ValueError('Expected lowercase SHA256')


class ConfirmationStore:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.execute('CREATE TABLE IF NOT EXISTS requirement_answers (id INTEGER PRIMARY KEY, idempotency_key TEXT UNIQUE NOT NULL, payload TEXT NOT NULL, record TEXT NOT NULL)')

    def append_answer(self, report_id, revision_id, requirement_sha256, candidate_sha256,
                      question_id, question_revision, role, reviewer, decision, notes,
                      scope, idempotency_key, *, selection=None):
        for name, value in [('report_id',report_id), ('revision_id',revision_id),
                            ('question_id',question_id), ('reviewer',reviewer),
                            ('idempotency_key',idempotency_key)]:
            _text(value,name)
        _fingerprint(requirement_sha256)
        _fingerprint(candidate_sha256)
        if role not in {'finance','it'} or decision not in {'accepted','rejected','needs_explanation'}:
            raise ValueError('Unsupported role or decision')
        if isinstance(question_revision, bool) or not isinstance(question_revision,(int,str)) or not str(question_revision).strip():
            raise ValueError('Invalid question revision')
        if not isinstance(notes,str):
            raise ValueError('notes must be text')
        if not isinstance(scope,list) or not scope or any(not isinstance(s,str) or not s.strip() for s in scope):
            raise ValueError('Explicit nonempty scope list required')
        payload = dict(report_id=report_id, revision_id=revision_id,
            requirement_sha256=requirement_sha256, candidate_sha256=candidate_sha256,
            question_id=question_id, question_revision=question_revision, role=role,
            reviewer=reviewer, decision=decision, notes=notes, scope=sorted(set(scope)),
            idempotency_key=idempotency_key)
        if selection is not None:
            if (not isinstance(selection,dict) or set(selection)!={'field_id','ref_id'}
                    or not isinstance(selection['field_id'],str)
                    or (selection['ref_id'] is not None and not isinstance(selection['ref_id'],str))):
                raise ValueError('Invalid physical field selection')
            payload['selection']=selection
        encoded = _json(payload)
        with sqlite3.connect(self.path) as db:
            db.execute('BEGIN IMMEDIATE')
            prior = db.execute('SELECT payload,record FROM requirement_answers WHERE idempotency_key=?',(idempotency_key,)).fetchone()
            if prior:
                if prior[0] != encoded:
                    raise ValueError('Idempotency key already binds a different answer')
                return json.loads(prior[1])
            cursor=db.execute('INSERT INTO requirement_answers(idempotency_key,payload,record) VALUES(?,?,?)',(idempotency_key,encoded,'{}'))
            record = dict(payload, id=cursor.lastrowid, created_at=datetime.now(timezone.utc).isoformat())
            record['sha256']=_sha(payload)
            db.execute('UPDATE requirement_answers SET record=? WHERE id=?',(_json(record),cursor.lastrowid))
        return record

    def snapshot(self, report_id, revision_id, requirement_sha256, candidate_sha256, question_versions):
        if not isinstance(question_versions,dict):
            raise ValueError('Explicit question versions required')
        _fingerprint(requirement_sha256)
        _fingerprint(candidate_sha256)
        with sqlite3.connect(self.path) as db:
            records=[json.loads(row[0]) for row in db.execute('SELECT record FROM requirement_answers ORDER BY id')]
        answers=[r for r in records if (r['report_id'],r['revision_id'],r['requirement_sha256'],r['candidate_sha256']) == (report_id,revision_id,requirement_sha256,candidate_sha256)]
        current={}
        for record in answers:
            if record['question_id'] in question_versions and record['question_revision']==question_versions[record['question_id']]:
                current[(record['question_id'],record['role'],record['reviewer'])]=record
        approved={}
        for role in ('finance','it'):
            accepted={s for r in current.values() if r['role']==role and r['decision']=='accepted' for s in r['scope']}
            blocked={s for r in current.values() if r['role']==role and r['decision']!='accepted' for s in r['scope']}
            approved[role]=sorted(accepted-blocked)
        result=dict(schema_version=1, report_id=report_id,revision_id=revision_id,
            parent_revision_id=None, requirement_sha256=requirement_sha256,
            candidate_sha256=candidate_sha256, question_versions=dict(question_versions),
            answers=answers,current_answers=list(current.values()), approved_scopes=approved)
        result['sha256']=_sha(result)
        return result
