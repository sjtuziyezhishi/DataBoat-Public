import hashlib
import json

import pytest

from report_agent.evaluation.scratch_control_runtime import execute_control_program, _context, ScratchReplayError
from report_agent.evaluation.scratch_snapshots import compile_snapshot


def fixture():
    identity = {'database': 'source', 'profile_id': 'synthetic-source', 'identity_mode': 'strict_reader'}
    source = {'state': 'measured', 'database_modified': False, 'identity': identity, 'context': {
        'database_collation': 'Chinese_PRC_CI_AS', 'tempdb_collation': 'Chinese_PRC_CI_AS',
        'local_datetime': '2026-11-11T12:34:56.123', 'session_language': 'us_english', 'date_first': 7}}
    packet = {'source_id': 'synthetic-input', 'context': {'identity': identity}, 'complete': True,
              'truncated': False, 'exact_row_count': 1, 'columns': [{'name': 'id', 'sql_type': 'int', 'nullable': False}], 'rows': [[1]]}
    raw = json.dumps(packet).encode()
    plan = compile_snapshot(raw, expected_sha256=hashlib.sha256(raw).hexdigest(), source_id=packet['source_id'],
                            context=packet['context'], table='source', max_rows=20)
    return source, plan


def context_call(packet):
    raw = json.dumps(packet).encode()
    return _context(raw, hashlib.sha256(raw).hexdigest())


@pytest.mark.parametrize('mutate', [
    lambda p: p.update(state='invented'),
    lambda p: p['context'].update(database_collation='x; DROP DATABASE master'),
    lambda p: p['context'].update(tempdb_collation='Latin1_General_100_BIN2'),
    lambda p: p['context'].update(date_first=True),
    lambda p: p['context'].update(date_first=8),
    lambda p: p['context'].update(local_datetime='2026-02-30T12:34:56.123'),
    lambda p: p['context'].update(local_datetime='2026-11-11T12:34:56Z'),
])
def test_source_context_rejects_unsupported_or_unsafe_replay(mutate):
    packet, _ = fixture(); mutate(packet)
    with pytest.raises(ValueError): context_call(packet)


def test_source_context_must_be_fingerprint_pinned():
    with pytest.raises(ValueError): _context(b'{}', '0' * 64)


class Connection:
    autocommit = False
    def __init__(self, identity): self.identity = identity; self.calls = []
    def cursor(self): return self
    def execute(self, sql, *args): self.calls.append(sql); return self
    def fetchone(self): return self.identity


def run(connection, *, changed_snapshot=False):
    ctx, plan = fixture()
    if changed_snapshot: ctx['identity'] = {**ctx['identity'], 'profile_id': 'wrong-source'}
    raw = json.dumps(ctx).encode()
    job = {'database': 'evoq_job_abcdef', 'user': 'job_abcdef', 'port': 15439, 'connection': connection,
           'input_tables': ['source'], 'snapshots': [{'source_sha256': plan['source_sha256']}]}
    return execute_control_program(job, 'SELECT id FROM dbo.source;', parameters={}, object_bindings={'dbo.source': 'inputs.source'},
                                   snapshots=[plan], source_context_raw=raw, source_context_sha256=hashlib.sha256(raw).hexdigest())


@pytest.mark.parametrize('identity', [
    ('company', '127.0.0.1', 15439, 0, 0, 'job_abcdef'),
    ('evoq_job_abcdef', '192.0.2.1', 15439, 0, 0, 'job_abcdef'),
    ('evoq_job_abcdef', '127.0.0.1', 15439, 1, 1, 'dbo'),
])
def test_runtime_refuses_nonisolated_or_privileged_identity_before_program(identity):
    c = Connection(identity)
    with pytest.raises(ScratchReplayError) as failure: run(c)
    assert 'identity mismatch' in failure.value.receipt['private_local_sql_diagnostic']
    assert len(c.calls) == 1
    assert all('SELECT id' not in sql for sql in c.calls)


def test_different_snapshot_source_is_refused_before_connection_access():
    c = Connection(None)
    with pytest.raises(ValueError, match='source identity'): run(c, changed_snapshot=True)
    assert c.calls == []
