"""Private knowledge administration and scoped retrieval for all applications.

Human identity/role here are explicit operator assertions. An application must
authenticate its operator before calling administrative methods. Knowledge
approval grants no database access and never approves a new report or query.
"""
from copy import deepcopy
from datetime import date

from .store import KnowledgeStore
from .terms import validate_term_metadata
from .validation import bounded_json, fingerprint, nonempty_text, sha256_text


_REQUIRED = {'entry_id', 'term', 'kind', 'source_id', 'organization', 'schema_sha256',
             'valid_from', 'raw_feedback_refs', 'scope', 'content'}
_OPTIONAL = {'version', 'valid_until', 'supersedes', 'reviewer', 'role', 'status'}
_CONTEXT = {'terms', 'source_id', 'organization', 'schema_sha256', 'on_date', 'scope'}


def _strings(value, name, limit):
    if not isinstance(value, list) or not value or len(value) > limit:
        raise ValueError(f'Explicit bounded {name} list required (maximum {limit})')
    for item in value:
        nonempty_text(item, name)


def _human(reviewer, role):
    nonempty_text(reviewer, 'reviewer')
    if len(reviewer) > 500 or role not in {'finance', 'it'}:
        raise ValueError('Explicit human finance/IT reviewer required')


def _check_record(row):
    if row.get('sha256') != fingerprint({k: v for k, v in row.items() if k not in {'sha256', 'created_at'}}):
        raise ValueError('Knowledge entry fingerprint mismatch')
    return row


def validate_context(context):
    """A trusted caller supplies source, organization, schema, date and scope."""
    context = bounded_json(context)
    if not isinstance(context, dict) or set(context) != _CONTEXT:
        raise ValueError('Explicit knowledge retrieval context required')
    for name in ('source_id', 'organization'):
        nonempty_text(context[name], name)
    sha256_text(context['schema_sha256'])
    nonempty_text(context['on_date'], 'on_date')
    date.fromisoformat(context['on_date'])
    _strings(context['terms'], 'terms', 20)
    _strings(context['scope'], 'scope', 100)
    return context


class SemanticRepository:
    """One append-only private store; no automatic legacy-feedback promotion."""

    def __init__(self, path, readonly=False):
        self.store = KnowledgeStore(path, readonly=readonly)

    def history(self, entry_id):
        nonempty_text(entry_id, 'entry_id')
        return [_check_record(row) for row in self.store.history(entry_id)]

    def propose(self, entry):
        value = bounded_json(entry)
        if not isinstance(value, dict) or not _REQUIRED <= set(value) or set(value)-(_REQUIRED | _OPTIONAL):
            raise ValueError('Explicit scoped knowledge proposal fields required')
        if value.get('status', 'proposed') != 'proposed':
            raise ValueError('New knowledge must remain proposed until explicit human approval')
        for name in ('entry_id', 'term', 'source_id', 'organization', 'valid_from'):
            nonempty_text(value[name], name)
        sha256_text(value['schema_sha256'])
        start = date.fromisoformat(value['valid_from'])
        if value.get('valid_until') is not None:
            nonempty_text(value['valid_until'], 'valid_until')
            if date.fromisoformat(value['valid_until']) < start:
                raise ValueError('Invalid knowledge validity interval')
        for name in ('scope', 'raw_feedback_refs'):
            _strings(value[name], name, 100)
        if not isinstance(value['content'], dict) or not value['content']:
            raise ValueError('Explicit nonempty knowledge content required')
        validate_term_metadata(value['content'])
        if 'supersedes' in value:
            nonempty_text(value['supersedes'], 'supersedes')
            if value['supersedes'] == value['entry_id']:
                raise ValueError('Knowledge cannot supersede itself')
            target = self.history(value['supersedes'])
            keys = ('term', 'kind', 'source_id', 'organization', 'schema_sha256')
            if (not target or any(target[-1].get(key) != value.get(key) for key in keys)
                    or set(target[-1]['scope']) != set(value['scope'])):
                raise ValueError('Knowledge can supersede only the same explicit context and scope')
        prior = self.history(value['entry_id'])
        value.setdefault('version', prior[-1]['version']+1 if prior else 1)
        value.setdefault('reviewer', 'unreviewed-proposal')
        value.setdefault('role', 'it')
        value['status'] = 'proposed'
        return self.store.put(value)

    def approve(self, entry_id, *, reviewer, role, proposal_sha256=None):
        _human(reviewer, role)
        prior = self.history(entry_id)
        if not prior or prior[-1]['status'] != 'proposed':
            raise ValueError('Approval requires the latest proposed knowledge version')
        latest = prior[-1]
        if proposal_sha256 is not None:
            sha256_text(proposal_sha256)
            if proposal_sha256 != latest['sha256']:
                raise ValueError('Approval must bind the latest proposal fingerprint')
        return self._transition(latest, 'approve', 'approved', reviewer, role)

    def revoke(self, entry_id, *, reviewer, role, reason, entry_sha256=None):
        _human(reviewer, role)
        nonempty_text(reason, 'reason')
        prior = self.history(entry_id)
        if not prior or prior[-1]['status'] != 'approved':
            raise ValueError('Revocation requires the latest approved knowledge version')
        latest = prior[-1]
        if entry_sha256 is not None:
            sha256_text(entry_sha256)
            if entry_sha256 != latest['sha256']:
                raise ValueError('Revocation must bind the latest entry fingerprint')
        return self._transition(latest, 'revoke', 'revoked', reviewer, role, reason=reason)

    def _transition(self, prior, action, status, reviewer, role, **details):
        value = {k: deepcopy(v) for k, v in prior.items() if k not in {'sha256', 'created_at'}}
        value.update(version=prior['version']+1, status=status, reviewer=reviewer, role=role,
            transition=dict(action=action, previous_sha256=prior['sha256'],
                            reviewer=reviewer, role=role, **details))
        bounded_json(value)
        return self.store.put(value)

    def retrieve(self, context, *, used_at='semantic_retrieval', input_sha256=None, record_use=True):
        """Return bounded nonconflicting entries and an exact immutable use receipt.

        Terms never broaden context. An entry's entire scope must be permitted.
        Optional dry retrieval creates no use receipt; normal retrieval records
        versions actually supplied, even though no new query is approved here.
        """
        context = validate_context(context)
        nonempty_text(used_at, 'used_at')
        if input_sha256 is not None:
            sha256_text(input_sha256)
        entries = {}
        matched_queries = {}
        for term in dict.fromkeys(context['terms']):
            for row in self.store.retrieve(term=term, **{k: context[k] for k in
                                          ('source_id', 'organization', 'schema_sha256', 'on_date')}):
                _check_record(row)
                bounded_json(row)
                if not set(row['scope']) <= set(context['scope']):
                    continue
                if not isinstance(row.get('content'), dict) or not row['content']:
                    raise ValueError('Reusable knowledge requires explicit content')
                entries[row['entry_id']] = row
                matched_queries.setdefault(row['entry_id'], set()).add(term)
                if len(entries) > 50:
                    raise ValueError('Knowledge entry budget exceeds 50')
        groups = {}
        for row in entries.values():
            identities = {('term', row['term'])}
            identities.update(('query', term) for term in matched_queries[row['entry_id']])
            if row['content'].get('concept_id'):
                identities.add(('concept', row['content']['concept_id']))
            for scope in row['scope']:
                for identity in identities:
                    groups.setdefault((identity, row['kind'], scope), []).append(row)
        conflicts = []
        blocked = set()
        seen_conflicts = set()
        for ((identity_kind, term), kind, scope), rows in sorted(groups.items()):
            if len({fingerprint(row['content']) for row in rows}) > 1:
                ids = sorted(row['entry_id'] for row in rows)
                blocked.update(ids)
                key = (kind, scope, tuple(ids))
                if key not in seen_conflicts:
                    seen_conflicts.add(key)
                    conflict = dict(term=term, kind=kind, scope=scope, entry_ids=ids)
                    if identity_kind == 'concept':
                        conflict['concept_id'] = term
                    conflicts.append(conflict)
        selected = [row for entry_id, row in sorted(entries.items()) if entry_id not in blocked]
        snapshot = dict(context=context, entries=selected, conflicts=conflicts)
        bounded_json(snapshot, byte_limit=262144)
        snapshot['sha256'] = fingerprint(snapshot)
        snapshot['receipt'] = self.store.record_use(selected, used_at, context['scope'],
            input_sha256 or snapshot['sha256']) if selected and record_use else None
        return snapshot
