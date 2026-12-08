"""Private feedback → proposal → verified knowledge; never executes enterprise SQL.

Curator identity is an administrative assertion, not authenticated company approval.
Hashes prove artifact binding, not the truth of a business interpretation.
"""
import hashlib
import json
import sqlite3
from copy import deepcopy
from pathlib import Path, PurePosixPath

from report_agent.requirements.confirmation import _json, _sha, _text
from report_agent.review.feedback_resolution import validate_source


def _read_ref(root, ref):
    name = ref.get('path', '')
    parts = PurePosixPath(name)
    path = (root/name).resolve()
    if not name or '\\' in name or ':' in name or parts.is_absolute() or '..' in parts.parts or not path.is_relative_to(root):
        raise ValueError('Evidence path escapes private workset')
    if path.stat().st_size > 32*1024*1024:
        raise ValueError('Evidence exceeds byte budget')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != ref.get('sha256'):
        raise ValueError('Evidence hash mismatch')
    return raw


def capture_feedback(store, resolution_path):
    """Idempotently snapshot original records; no automatic semantic extraction."""
    path = Path(resolution_path).resolve()
    ledger = json.loads(path.read_text(encoding='utf-8-sig'))
    observations = []
    for entry in ledger['entries']:
        raw = _read_ref(path.parent, entry['source'])
        record = validate_source(path.parent, entry['source'], ledger['report_id'], entry['feedback_ref'])
        canonical = json.dumps(record['original'], ensure_ascii=False, sort_keys=True, indent=2).encode('utf8')
        if record.get('original_sha256') != hashlib.sha256(canonical).hexdigest():
            raise ValueError('Original feedback fingerprint mismatch')
        value = dict(format='databoat.observation.v1', report_id=ledger['report_id'],
            candidate_sha256=ledger['candidate_sha256'], parent_sha256=ledger['parent_sha256'],
            feedback_ref=entry['feedback_ref'], source_sha256=hashlib.sha256(raw).hexdigest(),
            original_record=record, status='observed', automatic_approval=False)
        value['sha256'] = _sha(value)
        observations.append(value)
    with sqlite3.connect(store.path) as db:
        db.execute('CREATE TABLE IF NOT EXISTS knowledge_observations (sha256 TEXT PRIMARY KEY, record TEXT NOT NULL)')
        for value in observations:
            db.execute('INSERT OR IGNORE INTO knowledge_observations VALUES (?,?)', (value['sha256'], _json(value)))
    return observations


def propose_rule(store, observation_sha256, rule):
    """A curator/agent supplies an interpretation, explicitly kept proposed."""
    with sqlite3.connect(store.path) as db:
        found = db.execute('SELECT record FROM knowledge_observations WHERE sha256=?', (observation_sha256,)).fetchone()
    if not found:
        raise ValueError('Unknown feedback observation')
    observation = json.loads(found[0])
    if observation.get('format')!='databoat.observation.v1':
        raise ValueError('Legacy guidance requires original feedback resolution before rule promotion')
    allowed = {'entry_id','version','term','kind','source_id','organization','schema_sha256',
               'valid_from','valid_until','scope','content'}
    if not isinstance(rule, dict) or set(rule)-allowed or not isinstance(rule.get('content'), dict) or not rule['content']:
        raise ValueError('Explicit semantic interpretation required')
    return store.put({**deepcopy(rule), 'status': 'proposed', 'reviewer': 'unreviewed-extraction',
        'role': 'it', 'raw_feedback_refs': [observation['feedback_ref']],
        'observation': observation, 'business_approved': False})


def promote_rule(store, entry_id, resolution_path, *, reviewer, role, proposal_sha256):
    """Explicit curator action bound to applied feedback and verification bytes."""
    _text(reviewer, 'curator')
    if role not in {'finance','it'}:
        raise ValueError('Explicit finance/IT curator role required')
    history = store.history(entry_id)
    if not history:
        raise ValueError('Unknown knowledge proposal')
    proposal = history[-1]
    if proposal['status'] != 'proposed' or proposal['sha256'] != proposal_sha256:
        raise ValueError('Promotion must bind the latest proposed version')
    observation = proposal['observation']
    path = Path(resolution_path).resolve()
    raw = path.read_bytes()
    ledger = json.loads(raw.decode('utf-8-sig'))
    if (ledger['report_id'], ledger['candidate_sha256'], ledger['parent_sha256']) != (
            observation['report_id'], observation['candidate_sha256'], observation['parent_sha256']):
        raise ValueError('Resolution lineage mismatch')
    matches = [e for e in ledger['entries'] if e['feedback_ref'] == observation['feedback_ref']]
    if len(matches) != 1:
        raise ValueError('Exactly one original feedback entry required')
    entry = matches[0]
    validate_source(path.parent, entry['source'], ledger['report_id'], entry['feedback_ref'])
    if entry['source']['sha256'] != observation['source_sha256']:
        raise ValueError('Feedback source differs from observation')
    if entry.get('status') != 'applied' or entry.get('instruction_confirmed') is not True:
        raise ValueError('Unimplemented feedback cannot become reusable knowledge')
    if not entry.get('changes') or not entry.get('verification'):
        raise ValueError('Implementation and verification artifacts required')
    for ref in entry['changes']:
        _read_ref(path.parent, ref)
    scopes = set()
    for ref in entry['verification']:
        check = json.loads(_read_ref(path.parent, ref).decode('utf-8-sig'))
        if check.get('status') != 'passed' or check.get('candidate_sha256') != ledger['candidate_sha256']:
            raise ValueError('Verification must pass for the exact candidate')
        scope = check.get('scope')
        if not isinstance(scope, list) or any(not isinstance(s,str) for s in scope):
            raise ValueError('Named verification scope required')
        scopes.update(scope)
    if not set(proposal['scope']) <= scopes:
        raise ValueError('Knowledge scope exceeds verification scope')
    value = {**proposal, 'version': proposal['version']+1, 'status': 'approved',
        'reviewer': reviewer, 'role': role, 'promotion': {
            'proposal_sha256': proposal_sha256, 'resolution_sha256': hashlib.sha256(raw).hexdigest(),
            'candidate_sha256': ledger['candidate_sha256'], 'changes': entry['changes'],
            'verification': entry['verification'], 'curator': reviewer, 'role': role,
            'semantic_review': 'explicit_curator_assertion', 'business_approved': False}}
    return store.put(value)
