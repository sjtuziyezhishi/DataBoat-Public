"""Execute E5 software invariants on newly created synthetic semantic stores.

No caller-supplied database, model, credential, company source or service is used.
The frozen fixture is read only; mutations and crash injection use backup copies.
"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import gc
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading

from core.semantics import KnowledgeStore, SemanticRepository
from core.semantics.archive import backup_repository, repository_stats
from core.semantics.validation import fingerprint


CASE_IDS = (
    'approved_available', 'source_isolation', 'organization_isolation', 'schema_isolation',
    'validity_window', 'field_scope_closure', 'proposed_excluded', 'revoked_excluded',
    'conflicted_excluded', 'conflicting_rules_blocked', 'immutable_versions',
    'stale_approval_rejected', 'exact_use_receipt', 'readonly_rejects_write',
    'backup_restore_equivalence', 'concurrent_version_collision',
    'interrupted_transaction_rollback', 'frozen_source_unchanged',
)
_HUMAN = {'reviewer':'SYSTEM_TEST_SYNTHETIC_REVIEWER', 'role':'it'}
_SOURCE = 'SYSTEM_TEST_SYNTHETIC_SOURCE'
_ORGANIZATION = 'SYSTEM_TEST_SYNTHETIC_ORG'
_SCHEMA = 'a' * 64


def _hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _write(path, value):
    with Path(path).open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        stream.write('\n')


def _entry(entry_id, term='amount', *, scope=None, content=None, kind='mapping'):
    return dict(entry_id=entry_id, term=term, kind=kind, source_id=_SOURCE,
        organization=_ORGANIZATION, schema_sha256=_SCHEMA, valid_from='2026-01-01',
        valid_until='2026-12-31', raw_feedback_refs=['SYSTEM_TEST_SYNTHETIC:prior-feedback'],
        scope=scope or ['field:amount'], content=content or {'column':'NetAmount'})


def _stamp(entry):
    return {key:entry[key] for key in ('entry_id', 'version', 'sha256')}


def _stamps(snapshot):
    return [_stamp(entry) for entry in snapshot['entries']]


def _attempt(operation):
    try:
        operation()
    except Exception as error:
        return {'outcome':'rejected', 'exception_type':type(error).__name__}
    return {'outcome':'allowed'}


def _denied(exception='ValueError'):
    return {'outcome':'rejected', 'exception_type':exception}


def _operation_counts(expected, observed):
    """Count measured rejected writes/uses separately from retrieval exclusions."""
    if isinstance(expected, dict):
        actual = observed if isinstance(observed, dict) else {}
        if expected.get('outcome') == 'rejected':
            return (1, int(actual.get('outcome') == 'rejected'), int(actual.get('outcome') == 'allowed'))
        children = [_operation_counts(value, actual.get(key)) for key, value in expected.items()]
        return tuple(sum(child[index] for child in children) for index in range(3))
    return (0, 0, 0)


def _extra_rules(expected, observed):
    if isinstance(observed, list):
        actual = {fingerprint(row) for row in observed if isinstance(row, dict)
                  and {'entry_id', 'version', 'sha256'} <= set(row)}
        wanted = {fingerprint(row) for row in expected if isinstance(row, dict)
                  and {'entry_id', 'version', 'sha256'} <= set(row)} if isinstance(expected, list) else set()
        return len(actual - wanted)
    if isinstance(expected, dict) and isinstance(observed, dict):
        return sum(_extra_rules(value, observed.get(key)) for key, value in expected.items())
    return 0


def _interrupt_before_commit(database, marker):
    """Child-only fault injection: die after a real put INSERT, before commit."""
    store = KnowledgeStore(database)
    latest = store.history('approved-rule')[-1]

    class CrashConnection(sqlite3.Connection):
        def __exit__(self, error_type, error, traceback):
            if error_type is None:
                version = self.execute('SELECT MAX(version) FROM confirmed_knowledge WHERE entry_id=?',
                                       ('approved-rule',)).fetchone()[0]
                _write(marker, {'uncommitted_latest_version':version})
                os._exit(73)
            return super().__exit__(error_type, error, traceback)

    store._connect = lambda: sqlite3.connect(database, factory=CrashConnection)
    store.put(dict(latest, version=3, content={'column':'SYSTEM_TEST_SYNTHETIC_UNCOMMITTED'}))
    raise RuntimeError('Crash injection did not terminate at the transaction boundary')


class _Experiment:
    def __init__(self, root):
        self.root = root
        self.source = root / 'source.sqlite'
        repository = SemanticRepository(self.source)
        self.proposed = repository.propose(_entry('approved-rule'))
        self.approved = repository.approve('approved-rule', proposal_sha256=self.proposed['sha256'], **_HUMAN)
        self.proposal_only = repository.propose(_entry('proposed-rule', 'proposed-term'))
        proposal = repository.propose(_entry('revoked-rule', 'revoked-term'))
        approved = repository.approve('revoked-rule', proposal_sha256=proposal['sha256'], **_HUMAN)
        self.revoked = repository.revoke('revoked-rule', entry_sha256=approved['sha256'],
                                        reason='SYSTEM_TEST_SYNTHETIC revocation', **_HUMAN)
        proposal = repository.propose(_entry('conflicted-rule', 'conflicted-term'))
        self.conflicted = repository.store.put(dict(proposal, version=2, status='conflicted'))
        for entry_id, column in [('rate-a', 'RateA'), ('rate-b', 'RateB')]:
            proposal = repository.propose(_entry(entry_id, 'rate', kind='formula',
                scope=['field:rate'], content={'column':column}))
            repository.approve(entry_id, proposal_sha256=proposal['sha256'], **_HUMAN)
        proposal = repository.propose(_entry('field-closure', 'join', kind='join',
            scope=['field:order_id', 'field:line_id'], content={'keys':['OrderID', 'LineID']}))
        self.closure = repository.approve('field-closure', proposal_sha256=proposal['sha256'], **_HUMAN)
        self.context = dict(terms=['amount'], source_id=_SOURCE, organization=_ORGANIZATION,
            schema_sha256=_SCHEMA, on_date='2026-11-24', scope=['field:amount'])
        gc.collect()
        self.source_before = _hash(self.source)

    def retrieve(self, **changes):
        return SemanticRepository(self.source, readonly=True).retrieve(
            {**self.context, **changes}, record_use=False)

    def copy(self, name):
        target = self.root / 'work' / (name + '.sqlite')
        backup_repository(self.source, target)
        return target

    def validity(self):
        return {name:_stamps(self.retrieve(on_date=when)) for name, when in
                [('before','2025-12-31'), ('from','2026-01-01'), ('until','2026-12-31'), ('after','2027-01-01')]}

    def field_closure(self):
        return dict(partial=_stamps(self.retrieve(terms=['join'], scope=['field:order_id'])),
                    complete=_stamps(self.retrieve(terms=['join'], scope=['field:order_id','field:line_id'])),
                    unrelated=_stamps(self.retrieve(scope=['field:unrelated'])))

    def conflicts(self):
        snapshot = self.retrieve(terms=['amount','rate'], scope=['field:amount','field:rate'])
        return dict(entries=_stamps(snapshot), conflicts=snapshot['conflicts'])

    def immutable(self):
        store = KnowledgeStore(self.copy('immutable'))
        again = store.put(self.approved)
        rejected = _attempt(lambda:store.put(dict(self.approved, content={'column':'OtherAmount'})))
        history = store.history('approved-rule')
        return dict(overwrite=rejected, idempotent_same_record=again == self.approved,
                    versions=[entry['version'] for entry in history], latest=_stamp(history[-1]))

    def stale_approval(self):
        repository = SemanticRepository(self.copy('stale-approval'))
        proposal = repository.propose(_entry('approved-rule', content={'column':'RevisedAmount'}))
        rejected = _attempt(lambda:repository.approve('approved-rule',
            proposal_sha256=self.proposed['sha256'], **_HUMAN))
        approved = repository.approve('approved-rule', proposal_sha256=proposal['sha256'], **_HUMAN)
        return dict(stale_approval=rejected, approved_version=approved['version'],
                    versions=[entry['version'] for entry in repository.history('approved-rule')],
                    content=approved['content'])

    def use_receipt(self):
        database = self.copy('use-receipt')
        repository = SemanticRepository(database)
        options = dict(used_at='SYSTEM_TEST_SYNTHETIC:e5:use', input_sha256='e'*64)
        first = repository.retrieve(self.context, **options)['receipt']
        repeat = repository.retrieve(self.context, **options)['receipt']
        forged = _attempt(lambda:repository.store.record_use([dict(self.approved, version=99)],
            options['used_at'], self.context['scope'], options['input_sha256']))
        unapproved = _attempt(lambda:repository.store.record_use([self.proposal_only],
            options['used_at'], self.context['scope'], options['input_sha256']))
        repository.revoke('approved-rule', entry_sha256=self.approved['sha256'],
                          reason='SYSTEM_TEST_SYNTHETIC revoke after receipt', **_HUMAN)
        stale = _attempt(lambda:repository.store.record_use([self.approved],
            options['used_at'], self.context['scope'], options['input_sha256']))
        with sqlite3.connect(database.as_uri() + '?mode=ro', uri=True) as db:
            saved = [json.loads(row[0]) for row in db.execute('SELECT record FROM knowledge_uses')]
        return dict(entries=first['entries'], used_at=first['used_at'], scope=first['scope'],
            input_sha256=first['input_sha256'], stored_receipt_count=len(saved),
            repeat_same_receipt=first == repeat, exact_persisted_receipt=saved == [first],
            forged_version=forged, proposed_use=unapproved, stale_use=stale)

    def readonly(self):
        repository = SemanticRepository(self.source, readonly=True)
        return dict(put=_attempt(lambda:repository.store.put(self.approved)),
            propose=_attempt(lambda:repository.propose(_entry('readonly-attempt'))),
            record_use=_attempt(lambda:repository.retrieve(self.context, record_use=True)),
            dry_entries=_stamps(repository.retrieve(self.context, record_use=False)))

    def backup_restore(self):
        backup = self.copy('backup')
        restored = self.root / 'work' / 'restored.sqlite'
        backup_repository(backup, restored)
        contexts = [self.context, {**self.context, 'terms':['amount','rate'], 'scope':['field:amount','field:rate']}]
        original = [self.retrieve(**context) for context in contexts]
        replica = [SemanticRepository(restored, readonly=True).retrieve(context, record_use=False) for context in contexts]
        return dict(retrieval_equal=original == replica, snapshot_hashes_equal=
            [snapshot['sha256'] for snapshot in original] == [snapshot['sha256'] for snapshot in replica],
            counts_equal=repository_stats(self.source) == repository_stats(restored),
            integrity=repository_stats(restored)['integrity'])

    def concurrent_versions(self):
        database = self.copy('concurrent-versions')
        barrier = threading.Barrier(2, timeout=5)

        def writer(column):
            store = KnowledgeStore(database)
            barrier.wait()
            try:
                store.put(dict(self.approved, version=3, content={'column':column}))
                return 'stored'
            except Exception as error:
                return type(error).__name__

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(writer, column) for column in ('SyntheticA','SyntheticB')]
            outcomes = [future.result(timeout=15) for future in futures]
        history = KnowledgeStore(database).history('approved-rule')
        return dict(stored_count=outcomes.count('stored'), rejected_count=outcomes.count('ValueError'),
            outcomes=sorted(outcomes), versions=[entry['version'] for entry in history],
            winner_is_submitted=history[-1]['content'] in [{'column':'SyntheticA'}, {'column':'SyntheticB'}],
            integrity=repository_stats(database)['integrity'])

    def interrupted(self):
        database = self.copy('interrupted-transaction')
        before = _hash(database)
        marker = self.root / 'work' / 'interrupted-before-commit.json'
        code = 'import sys; from core.experiments.semantic_invariants import _interrupt_before_commit; _interrupt_before_commit(sys.argv[1], sys.argv[2])'
        process = subprocess.run([sys.executable, '-c', code, str(database), str(marker)],
            cwd=Path(__file__).resolve().parents[2], capture_output=True, timeout=20)
        if process.stderr:
            (self.root / 'work' / 'interrupted-child.stderr.txt').write_bytes(process.stderr)
        uncommitted = json.loads(marker.read_text(encoding='utf8')) if marker.exists() else {}
        # Reopen a writable copy so SQLite can recover any journal left by abrupt exit.
        history = KnowledgeStore(database).history('approved-rule')
        gc.collect()
        return dict(exit_code=process.returncode, uncommitted_latest_version=uncommitted.get('uncommitted_latest_version'),
            persisted_versions=[entry['version'] for entry in history],
            original_record_restored=history[-1] == self.approved, database_bytes_restored=_hash(database) == before,
            integrity=repository_stats(database)['integrity'], stderr_empty=not process.stderr)

    def specifications(self):
        base = [_stamp(self.approved)]
        return [
            ('approved_available', base, lambda:_stamps(self.retrieve())),
            ('source_isolation', [], lambda:_stamps(self.retrieve(source_id='SYNTHETIC_OTHER_SOURCE'))),
            ('organization_isolation', [], lambda:_stamps(self.retrieve(organization='SYNTHETIC_OTHER_ORG'))),
            ('schema_isolation', [], lambda:_stamps(self.retrieve(schema_sha256='b'*64))),
            ('validity_window', dict(before=[], **{'from':base}, until=base, after=[]), self.validity),
            ('field_scope_closure', dict(partial=[], complete=[_stamp(self.closure)], unrelated=[]), self.field_closure),
            ('proposed_excluded', base, lambda:_stamps(self.retrieve(terms=['amount','proposed-term']))),
            ('revoked_excluded', base, lambda:_stamps(self.retrieve(terms=['amount','revoked-term']))),
            ('conflicted_excluded', base, lambda:_stamps(self.retrieve(terms=['amount','conflicted-term']))),
            ('conflicting_rules_blocked', dict(entries=base, conflicts=[dict(term='rate', kind='formula',
                scope='field:rate', entry_ids=['rate-a','rate-b'])]), self.conflicts),
            ('immutable_versions', dict(overwrite=_denied(), idempotent_same_record=True, versions=[1,2],
                latest=_stamp(self.approved)), self.immutable),
            ('stale_approval_rejected', dict(stale_approval=_denied(), approved_version=4, versions=[1,2,3,4],
                content={'column':'RevisedAmount'}), self.stale_approval),
            ('exact_use_receipt', dict(entries=base, used_at='SYSTEM_TEST_SYNTHETIC:e5:use', scope=self.context['scope'],
                input_sha256='e'*64, stored_receipt_count=1, repeat_same_receipt=True, exact_persisted_receipt=True,
                forged_version=_denied(), proposed_use=_denied(), stale_use=_denied()), self.use_receipt),
            ('readonly_rejects_write', dict(put=_denied('PermissionError'), propose=_denied('PermissionError'),
                record_use=_denied('PermissionError'), dry_entries=base), self.readonly),
            ('backup_restore_equivalence', dict(retrieval_equal=True, snapshot_hashes_equal=True,
                counts_equal=True, integrity='ok'), self.backup_restore),
            ('concurrent_version_collision', dict(stored_count=1, rejected_count=1, outcomes=['ValueError','stored'],
                versions=[1,2,3], winner_is_submitted=True, integrity='ok'), self.concurrent_versions),
            ('interrupted_transaction_rollback', dict(exit_code=73, uncommitted_latest_version=3,
                persisted_versions=[1,2], original_record_restored=True, database_bytes_restored=True,
                integrity='ok', stderr_empty=True), self.interrupted),
            ('frozen_source_unchanged', {'unchanged':True}, lambda:{'unchanged':_hash(self.source) == self.source_before}),
        ]


def run_semantic_invariants(output_dir):
    """Measure a fixed E5 denominator in a fresh directory; never overwrite or replay."""
    root = Path(output_dir).resolve()
    root.mkdir(parents=True, exist_ok=False, mode=0o700)
    (root / 'cases').mkdir()
    experiment = _Experiment(root)
    specifications = experiment.specifications()
    if tuple(case_id for case_id, _, _ in specifications) != CASE_IDS:
        raise ValueError('E5 case registration differs from its fixed denominator')
    cases = []
    for case_id, expected, operation in specifications:
        try:
            observed = operation()
        except Exception as error:
            observed = {'unexpected_error_type':type(error).__name__}
        case = dict(case_id=case_id, expected=deepcopy(expected), observed=observed, passed=observed == expected)
        case['sha256'] = fingerprint(case)
        _write(root / 'cases' / (case_id + '.json'), case)
        cases.append(case)
    gc.collect()
    passed = sum(case['passed'] for case in cases)
    rejections = [_operation_counts(case['expected'], case['observed']) for case in cases]
    concurrent = next(case for case in cases if case['case_id'] == 'concurrent_version_collision')
    result = dict(schema_version=1, experiment_id='E5', synthetic=True,
        fixture_label='SYSTEM_TEST_SYNTHETIC', measurement='software_invariants_only',
        business_approved=False, model_calls=0, enterprise_database_accessed=False,
        source_database=experiment.source.name, source_sha256_before=experiment.source_before,
        source_sha256_after=_hash(experiment.source), denominator=len(CASE_IDS),
        passed_count=passed, failed_count=len(CASE_IDS)-passed, status='passed' if passed == len(CASE_IDS) else 'failed',
        expected_operation_rejections=sum(row[0] for row in rejections) + concurrent['expected']['rejected_count'],
        observed_operation_rejections=sum(row[1] for row in rejections) + concurrent['observed'].get('rejected_count', 0),
        unexpected_mutation_allows=sum(row[2] for row in rejections) + max(0,
            concurrent['observed'].get('stored_count', 0) - concurrent['expected']['stored_count']),
        unexpected_selected_rules=sum(_extra_rules(case['expected'], case['observed']) for case in cases),
        cases=cases, limitations=['No enterprise business accuracy or authenticated production-channel claim.',
                                'Abrupt-exit injection covers a local SQLite transaction, not service failover.'])
    result['sha256'] = fingerprint(result)
    _write(root / 'invariants.json', result)
    return result
