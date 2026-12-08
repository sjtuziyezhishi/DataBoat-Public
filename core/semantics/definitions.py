"""Evidence-bound business definitions, separate from executable physical rules.

The owner authorizes reuse of already explicit original answers; that assertion
is kept apart from the original reviewer and the overall report verdict. This
repository never changes observations, report approvals or legacy knowledge.
"""
from contextlib import closing
from copy import deepcopy
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

from .terms import alias_key
from .validation import bounded_json, canonical_json, fingerprint, nonempty_text, sha256_text


_RULE_REQUIRED = {'entry_id', 'term', 'aliases', 'kind', 'concept_id', 'domain',
    'report_ids', 'scope', 'valid_from', 'content', 'technical_binding'}
_RULE_OPTIONAL = {'valid_until'}
_EVIDENCE = {'observation_sha256', 'report_id', 'candidate_sha256', 'question_id',
    'question_revision', 'excerpts'}
_AUTHORIZATION = {'kind', 'reference', 'request_sha256', 'curator'}
_CONTEXT = {'report_ids', 'terms', 'on_date', 'scope'}
_KINDS = {'mapping', 'join', 'formula', 'negative_fact', 'term'}


def _text(value, name):
    nonempty_text(value, name)
    if len(value) > 500:
        raise ValueError(f'{name} exceeds 500 characters')


def _strings(value, name, maximum=100, *, empty=False):
    if (not isinstance(value, list) or len(value) > maximum or
            (not value and not empty)):
        raise ValueError(f'Explicit bounded {name} list required')
    for item in value:
        _text(item, name)
    if len(set(value)) != len(value):
        raise ValueError(f'Duplicate {name} values')


def _keys(value, required, optional=(), *, name):
    if not isinstance(value, dict) or not required <= set(value) or set(value)-set(required)-set(optional):
        raise ValueError(f'Explicit {name} fields required')


def _authorization(value):
    _keys(value, _AUTHORIZATION, name='owner authorization')
    if value['kind'] != 'owner_authorized_existing_confirmation':
        raise ValueError('Explicit owner authorization required')
    _text(value['reference'], 'authorization reference')
    _text(value['curator'], 'curator')
    sha256_text(value['request_sha256'])
    return value


def _rule(value):
    _keys(value, _RULE_REQUIRED, _RULE_OPTIONAL, name='business definition')
    for key in ('entry_id', 'term', 'concept_id', 'domain'):
        _text(value[key], key)
    if value['kind'] not in _KINDS:
        raise ValueError('Unsupported knowledge kind')
    _strings(value['aliases'], 'aliases', 20, empty=True)
    for key in ('report_ids', 'scope'):
        _strings(value[key], key)
    _text(value['valid_from'], 'valid_from')
    start = date.fromisoformat(value['valid_from'])
    if value.get('valid_until') is not None:
        _text(value['valid_until'], 'valid_until')
        if date.fromisoformat(value['valid_until']) < start:
            raise ValueError('Invalid definition validity interval')
    content = value['content']
    if (not isinstance(content, dict) or not content or not any(
            isinstance(content.get(key), str) and content[key].strip()
            for key in ('statement', 'definition'))):
        raise ValueError('Explicit nonempty definition or statement required')
    binding = value['technical_binding']
    _keys(binding, {'status', 'physical_refs'}, name='technical binding')
    if binding['status'] not in {'pending', 'not_required'} or binding['physical_refs'] != []:
        raise ValueError('Definition adoption cannot authorize physical execution')
    return value


def _json_object(text, name):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError(f'Duplicate JSON key in {name}')
            value[key] = item
        return value
    try:
        result = json.loads(text, object_pairs_hook=unique)
    except (TypeError, json.JSONDecodeError) as error:
        raise ValueError(f'Invalid {name} JSON') from error
    if not isinstance(result, dict):
        raise ValueError(f'{name} must be an object')
    return bounded_json(result, byte_limit=32*1024*1024)


def _encoded(value):
    # This is the exact original/archive encoding used by review.archive.
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False).encode('utf8')


def _notes_texts(notes):
    """Legacy notes can contain a JSON body; keep literal strings, never paraphrase."""
    if not isinstance(notes, str) or not notes.strip():
        raise ValueError('Original notes required for literal excerpts')
    result = [notes]
    try:
        parsed = json.loads(notes)
    except (ValueError, TypeError):
        return result
    def collect(value):
        if isinstance(value, str):
            result.append(value)
        elif isinstance(value, list):
            for child in value:
                collect(child)
        elif isinstance(value, dict):
            for child in value.values():
                collect(child)
    collect(parsed)
    return result


def _legacy_answer_witnesses(payload, excerpts):
    """Bind literal old per-answer notes without inventing modern question IDs.

    This is a separate, precisely recognized older submission format. Its top
    level note is a whole-report comment; titles and states identify answers but
    never supply instruction text. Pending states can contain explicit guidance,
    whereas an explicitly rejected answer cannot witness definition reuse.
    """
    if any(payload.get(key) is not None for key in ('question_id', 'question_revision')):
        raise ValueError('Legacy answer notes require null modern question identity')
    _keys(payload, {'audience', 'reviewer', 'overall', 'note', 'answers', 'updated'},
        {'question_id', 'question_revision'}, name='legacy answer payload')
    answers = payload['answers']
    if not isinstance(answers, list) or not 1 <= len(answers) <= 100:
        raise ValueError('Explicit bounded legacy answers required (maximum 100)')
    seen_ids = set()
    for answer in answers:
        _keys(answer, {'id', 'title', 'state', 'note'}, name='legacy answer')
        if type(answer['id']) is not int or answer['id'] in seen_ids:
            raise ValueError('Unique original integer legacy answer id required')
        seen_ids.add(answer['id'])
        for key in ('title', 'state'):
            if not isinstance(answer[key], str) or len(answer[key]) > 500:
                raise ValueError('Bounded original legacy answer '+key+' required')
        # Empty unrelated answers were submitted by the original form. They
        # remain in the raw source but cannot match a nonempty excerpt.
        if not isinstance(answer['note'], str) or len(answer['note'].encode('utf8')) > 65536:
            raise ValueError('Bounded original legacy answer note required')
    witnesses = []
    for excerpt in excerpts:
        matches = [answer for answer in answers if excerpt in answer['note'] and
            (alias_key(answer['state']) if answer['state'].strip() else '') not in {'rejected', '已拒绝', '拒绝'}]
        if not matches:
            raise ValueError('Excerpt must match an eligible original legacy answer note')
        witnesses.extend({'excerpt': excerpt, 'id': answer['id'],
            'title': answer['title'], 'state': answer['state']} for answer in matches)
    return witnesses


def _test_source(value):
    return isinstance(value, str) and any(token in value.casefold()
        for token in ('system_test', 'system-test', 'synthetic', 'legacy-guidance'))


def _source(db, evidence):
    """Read exact source TEXT in the caller's transaction and verify every layer."""
    _keys(evidence, _EVIDENCE, name='evidence')
    sha256_text(evidence['observation_sha256'])
    sha256_text(evidence['candidate_sha256'])
    _text(evidence['report_id'], 'report_id')
    for name in ('question_id', 'question_revision'):
        if evidence[name] is not None:
            _text(evidence[name], name)
    excerpts = evidence['excerpts']
    if (not isinstance(excerpts, list) or not excerpts or len(excerpts) > 100 or
            any(not isinstance(item, str) or not item.strip() for item in excerpts)):
        raise ValueError('Explicit nonempty literal excerpts required')
    if not _has_table(db, 'knowledge_observations'):
        raise ValueError('Original knowledge observations unavailable')
    stored = db.execute('SELECT record FROM knowledge_observations WHERE sha256=?',
        (evidence['observation_sha256'],)).fetchone()
    if not stored or not isinstance(stored[0], str) or len(stored[0].encode('utf8')) > 32*1024*1024:
        raise ValueError('Unknown or oversized observation')
    raw_text = stored[0]
    observation = _json_object(raw_text, 'observation')
    if (observation.get('sha256') != evidence['observation_sha256'] or
            fingerprint({k: v for k, v in observation.items() if k != 'sha256'}) != observation.get('sha256')):
        raise ValueError('Observation fingerprint mismatch')
    if observation.get('format') != 'databoat.observation.v1':
        raise ValueError('Legacy guidance cannot define confirmed business knowledge')
    if (observation.get('status') != 'observed' or observation.get('automatic_approval') is not False):
        raise ValueError('Original observation state required')
    archive = observation.get('original_record')
    if not isinstance(archive, dict) or archive.get('format') != 'evoquery.feedback-archive.v1':
        raise ValueError('Original feedback archive required')
    original = archive.get('original')
    if not isinstance(original, dict):
        raise ValueError('Original feedback object required')
    if archive.get('original_sha256') != hashlib.sha256(_encoded(original)).hexdigest():
        raise ValueError('Original feedback fingerprint mismatch')
    if observation.get('source_sha256') != hashlib.sha256(_encoded(archive)).hexdigest():
        raise ValueError('Archive fingerprint mismatch')
    for container in (observation, archive, original):
        if any(_test_source(container.get(key)) for key in ('source_id', 'source_format', 'format', 'reviewer')):
            raise ValueError('Synthetic or test source cannot define business guidance')
        if container.get('synthetic') is True or container.get('system_test') is True:
            raise ValueError('Synthetic or test source cannot define business guidance')
    if (archive.get('table') not in {'reviews', 'clarifications'} or
            type(archive.get('source_record_id')) is not int or archive['source_record_id'] < 1):
        raise ValueError('Original feedback identity required')
    _text(archive.get('source_id'), 'source_id')
    identity = f"{archive['source_id']}:{archive['table']}:{archive['source_record_id']}"
    if observation.get('feedback_ref') != identity or original.get('id') != archive['source_record_id']:
        raise ValueError('Original feedback identity mismatch')
    if (observation.get('report_id') != evidence['report_id'] or
            archive.get('report_id') != evidence['report_id'] or
            observation.get('candidate_sha256') != evidence['candidate_sha256']):
        raise ValueError('Original report or candidate binding mismatch')
    if original.get('cpt_sha256') is not None and original['cpt_sha256'] != evidence['candidate_sha256']:
        raise ValueError('Original reviewed candidate binding mismatch')
    payload = _json_object(original.get('payload'), 'original payload')
    reviewer = payload.get('reviewer')
    _text(reviewer, 'original reviewer')
    if _test_source(reviewer):
        raise ValueError('System test reviewer cannot define business guidance')
    audience, role = payload.get('audience'), payload.get('role')
    if audience is not None and role is not None and audience != role:
        raise ValueError('Original reviewer role and audience disagree')
    role = audience if audience is not None else role
    if role not in {'finance', 'it'}:
        raise ValueError('Explicit original finance/IT role or audience required')
    for name in ('instruction_confirmed', 'explicit_instruction'):
        if name in payload and payload[name] is not True:
            raise ValueError('Original feedback is not an explicit instruction')
    if 'confirmation' in payload and payload['confirmation'] != 'explicit_instruction':
        raise ValueError('Original feedback is not an explicit instruction')
    # Overall verdict intentionally remains untouched: a pending report can
    # contain explicit individual definitions. Absent legacy identity stays null.
    for name in ('question_id', 'question_revision'):
        if payload.get(name) != evidence[name]:
            raise ValueError('Original question binding mismatch')
    result = {**deepcopy(evidence), 'reviewer': reviewer, 'role': role,
        'observation_record_text': raw_text}
    if 'notes' in payload:
        texts = _notes_texts(payload['notes'])
        if any(not any(excerpt in note for note in texts) for excerpt in excerpts):
            raise ValueError('Excerpt must be an exact substring of original notes')
    else:
        result['legacy_answer_witnesses'] = _legacy_answer_witnesses(payload, excerpts)
    return result


def _has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _record(value):
    return {**value, 'sha256': fingerprint(value), 'created_at': datetime.now(timezone.utc).isoformat()}


def _check_stored(row):
    entry_id, version, payload_text, record_text = row
    value = _json_object(record_text, 'stored definition')
    body = {key: item for key, item in value.items() if key not in {'sha256', 'created_at'}}
    if (value.get('entry_id') != entry_id or value.get('version') != version or
            value.get('sha256') != fingerprint(body) or canonical_json(body) != payload_text):
        raise ValueError('Stored definition fingerprint mismatch')
    return value


def _head(db, entry_id):
    if not _has_table(db, 'knowledge_definitions'):
        return None
    row = db.execute('SELECT entry_id,version,payload,record FROM knowledge_definitions WHERE entry_id=? ORDER BY version DESC LIMIT 1', (entry_id,)).fetchone()
    return _check_stored(row) if row else None


def _schema(db):
    db.execute('CREATE TABLE IF NOT EXISTS knowledge_definitions (entry_id TEXT NOT NULL, version INTEGER NOT NULL, payload TEXT NOT NULL, record TEXT NOT NULL, PRIMARY KEY(entry_id,version))')
    db.execute('CREATE TABLE IF NOT EXISTS knowledge_definition_uses (sha256 TEXT PRIMARY KEY, record TEXT NOT NULL)')


def _insert(db, record):
    body = {key: value for key, value in record.items() if key not in {'sha256', 'created_at'}}
    db.execute('INSERT INTO knowledge_definitions VALUES(?,?,?,?)',
        (record['entry_id'], record['version'], canonical_json(body), canonical_json(record)))


def validate_definition_context(context):
    value = bounded_json(context)
    _keys(value, _CONTEXT, name='definition retrieval context')
    for name, maximum in (('report_ids', 100), ('terms', 20), ('scope', 100)):
        _strings(value[name], name, maximum)
    _text(value['on_date'], 'on_date')
    date.fromisoformat(value['on_date'])
    return value


class BusinessDefinitionRepository:
    """Append definitions in the existing private DB without physical metadata fiction."""

    def __init__(self, path, readonly=False):
        if type(readonly) is not bool:
            raise ValueError('readonly must be boolean')
        self.path = str(path)
        self.readonly = readonly

    def _connect(self, *, writable=False):
        if writable and self.readonly:
            raise PermissionError('Business definition repository is readonly')
        path = Path(self.path).resolve()
        if not path.is_file():
            raise FileNotFoundError(path)
        return sqlite3.connect(path.as_uri()+('?mode=rw' if writable else '?mode=ro'), uri=True, timeout=30)

    def adopt(self, bundle, apply=False):
        if type(apply) is not bool:
            raise ValueError('apply must be boolean')
        if apply and self.readonly:
            raise PermissionError('Business definition repository is readonly')
        bundle = bounded_json(bundle, byte_limit=4*1024*1024)
        _keys(bundle, {'format', 'authorization', 'decisions'}, name='adoption bundle')
        if bundle['format'] != 'databoat.confirmed-definitions.v1':
            raise ValueError('Unsupported adoption bundle format')
        authorization = _authorization(bundle['authorization'])
        decisions = bundle['decisions']
        if not isinstance(decisions, list) or not 1 <= len(decisions) <= 100:
            raise ValueError('Explicit bounded decisions required (maximum 100)')
        bundle_sha256 = fingerprint(bundle)
        with closing(self._connect(writable=apply)) as db, db:
            db.execute('BEGIN IMMEDIATE' if apply else 'BEGIN')
            prepared = []
            seen_ids = set()
            existing = 0
            # Read all exact observation TEXT, validate all evidence and check all
            # immutable heads before DDL or INSERT, under the same SQLite lock.
            for decision in decisions:
                _keys(decision, {'rule', 'evidence', 'confirmation'}, name='adoption decision')
                if decision['confirmation'] != 'explicit_instruction':
                    raise ValueError('Explicit instruction confirmation required')
                rule = _rule(decision['rule'])
                if rule['entry_id'] in seen_ids:
                    raise ValueError('Duplicate definition entry_id in bundle')
                seen_ids.add(rule['entry_id'])
                evidence = decision['evidence']
                if not isinstance(evidence, list) or not 1 <= len(evidence) <= 100:
                    raise ValueError('Explicit bounded original evidence required')
                sources = [_source(db, item) for item in evidence]
                if not set(rule['report_ids']) <= {item['report_id'] for item in sources}:
                    raise ValueError('Definition report_ids exceed original evidence reports')
                value = {**rule, 'version': 1, 'status': 'approved', 'evidence': sources,
                    'definition_reuse_approved': True, 'business_approved': False,
                    'physical_execution_approved': False,
                    'adoption': {'authorization': authorization, 'bundle_sha256': bundle_sha256,
                        'decision_sha256': fingerprint(decision), 'confirmation': 'explicit_instruction'}}
                latest = _head(db, rule['entry_id'])
                if latest is not None:
                    if latest['status'] == 'revoked':
                        raise ValueError('A revoked definition cannot be resurrected by reimport')
                    if latest['version'] != 1 or latest['sha256'] != fingerprint(value):
                        raise ValueError('Definition identity collision: versions are immutable or source TEXT changed')
                    prepared.append((latest, False))
                    existing += 1
                else:
                    prepared.append((_record(value), True))
            if apply:
                _schema(db)
                for record, is_new in prepared:
                    if is_new:
                        _insert(db, record)
            return {'format': 'databoat.definition-adoption.v1', 'bundle_sha256': bundle_sha256,
                'applied': apply, 'added': len(prepared)-existing, 'existing': existing,
                'entries': [record for record, _ in prepared],
                'definition_reuse_approved': apply,
                'business_approved': False, 'physical_execution_approved': False}

    def history(self, entry_id):
        _text(entry_id, 'entry_id')
        with closing(self._connect()) as db:
            if not _has_table(db, 'knowledge_definitions'):
                return []
            return [_check_stored(row) for row in db.execute(
                'SELECT entry_id,version,payload,record FROM knowledge_definitions WHERE entry_id=? ORDER BY version', (entry_id,))]

    def revoke(self, entry_id, *, reason, authorization, expected_sha256):
        if self.readonly:
            raise PermissionError('Business definition repository is readonly')
        _text(entry_id, 'entry_id')
        nonempty_text(reason, 'reason')
        authorization = _authorization(bounded_json(authorization))
        sha256_text(expected_sha256)
        with closing(self._connect(writable=True)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            latest = _head(db, entry_id)
            if not latest or latest['status'] != 'approved':
                raise ValueError('Revocation requires latest approved definition')
            if latest['sha256'] != expected_sha256:
                raise ValueError('Revocation fingerprint must match the latest head')
            value = {key: deepcopy(item) for key, item in latest.items() if key not in {'sha256', 'created_at'}}
            value.update(version=latest['version']+1, status='revoked', definition_reuse_approved=False, transition={
                'action': 'revoke', 'previous_sha256': expected_sha256, 'reason': reason,
                'authorization': authorization})
            record = _record(value)
            _insert(db, record)
            return record

    def retrieve(self, context, record_use=True):
        if type(record_use) is not bool:
            raise ValueError('record_use must be boolean')
        context = validate_definition_context(context)
        when = date.fromisoformat(context['on_date'])
        # A receipt pins the exact read snapshot. A concurrent withdrawal cannot
        # slip between selecting approved versions and writing their receipt.
        writable = record_use and not self.readonly
        with closing(self._connect(writable=writable)) as db, db:
            db.execute('BEGIN IMMEDIATE' if writable else 'BEGIN')
            rows = []
            if _has_table(db, 'knowledge_definitions'):
                rows = [_check_stored(row) for row in db.execute(
                    'SELECT k.entry_id,k.version,k.payload,k.record FROM knowledge_definitions k WHERE version=(SELECT MAX(version) FROM knowledge_definitions v WHERE v.entry_id=k.entry_id)')]
            applicable = {}
            queries = {}
            for row in rows:
                if (row['status'] != 'approved' or not set(context['report_ids']) <= set(row['report_ids']) or
                        not set(row['scope']) <= set(context['scope']) or
                        date.fromisoformat(row['valid_from']) > when or
                        (row.get('valid_until') and when > date.fromisoformat(row['valid_until']))):
                    continue
                matched = {alias_key(term) for term in context['terms'] if row['term'] == term or
                    alias_key(term) in {alias_key(alias) for alias in row['aliases']}}
                if matched:
                    applicable[row['entry_id']] = row
                    queries[row['entry_id']] = matched
            if len(applicable) > 100:
                raise ValueError('Definition retrieval entry budget exceeds 100')
            groups = {}
            for row in applicable.values():
                identities = {('query', query) for query in queries[row['entry_id']]}
                identities.add(('concept', row['concept_id']))
                for scope in row['scope']:
                    for identity in identities:
                        groups.setdefault((identity, row['kind'], scope), []).append(row)
            conflicts, blocked, seen = [], set(), set()
            for ((identity_kind, term), kind, scope), members in sorted(groups.items()):
                if len({fingerprint(row['content']) for row in members}) > 1:
                    ids = sorted(row['entry_id'] for row in members)
                    blocked.update(ids)
                    key = kind, scope, tuple(ids)
                    if key not in seen:
                        seen.add(key)
                        conflict = {'term': term, 'kind': kind, 'scope': scope, 'entry_ids': ids}
                        if identity_kind == 'concept':
                            conflict['concept_id'] = term
                        conflicts.append(conflict)
            selected = [row for key, row in sorted(applicable.items()) if key not in blocked]
            snapshot = {'context': context, 'entries': selected, 'conflicts': conflicts}
            bounded_json(snapshot, byte_limit=32*1024*1024)
            snapshot['sha256'] = fingerprint(snapshot)
            snapshot['receipt'] = None
            if selected and record_use:
                if self.readonly:
                    raise PermissionError('Business definition repository is readonly')
                receipt = {'format': 'databoat.definition-use.v1', 'stage': 'retrieved',
                    'consumer_invoked': False, 'entries': [{'entry_id': row['entry_id'],
                        'version': row['version'], 'sha256': row['sha256']} for row in selected],
                    'context': context, 'input_sha256': fingerprint(context),
                    'retrieval_sha256': snapshot['sha256']}
                receipt['sha256'] = fingerprint(receipt)
                db.execute('INSERT OR IGNORE INTO knowledge_definition_uses VALUES(?,?)',
                    (receipt['sha256'], canonical_json(receipt)))
                snapshot['receipt'] = receipt
            return snapshot
