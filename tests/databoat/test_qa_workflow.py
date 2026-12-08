"""Synthetic QA checks exercise the shared semantic store and actual query gate."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

import pytest

from report_agent.requirements.contracts import artifact_hash
from report_agent.requirements.generation import source_identity
from report_agent.knowledge.store import KnowledgeStore


SQL = 'SELECT o.Code AS order_number FROM dbo.Orders AS o WHERE o.Org = @org'


def write(path, value):
    path.write_text(json.dumps(value), encoding='utf-8')
    return str(path)


def setup_job(tmp_path):
    resources = [{'database': 'demo', 'schema': 'dbo', 'table': 'Orders',
                  'source_sha256': 'a' * 64, 'provenance': 'synthetic fixture',
                  'columns': [{'name': 'Code', 'type': 'nvarchar'},
                              {'name': 'Org', 'type': 'nvarchar'}]}]
    runtime = dict(source_id='synthetic', database='demo', resources=resources,
                   profile_id='reader', profiles_file='private-secret-profile.json',
                   expected_address='192.0.2.1', password='do-not-send-to-model',
                   qa_scope=dict(subjects=['user:a', 'user:b'], company_scope='DEMO01',
                                 department_id='pilot', scope_bindings={'company_scope': 'org'},
                                 knowledge_scope=['field:order_number']))
    identity = source_identity(runtime)
    contract = dict(source_id='synthetic', database='demo', resources=resources,
                    source_identity=identity, source_identity_sha256=artifact_hash(identity),
                    columns=[{'name': 'order_number', 'type': 'text'}],
                    parameters={'org': {'type': 'text'}}, required_predicates=['o.Org = @org'],
                    source_expression='dbo.Orders AS o',
                    projection_expressions={'order_number': 'o.Code'}, required_joins=[])
    schema = artifact_hash({'resources': resources})
    knowledge = dict(database=str(tmp_path / 'knowledge.sqlite'), terms=['order'],
                     source_id='synthetic', organization='DEMO01', schema_sha256=schema,
                     on_date='2026-11-24', scope=['field:order_number'])
    store = KnowledgeStore(knowledge['database'])
    saved = store.put(dict(entry_id='orders', version=1, term='order', kind='mapping', role='it',
                           reviewer='human', status='approved', source_id='synthetic',
                           organization='DEMO01', schema_sha256=schema, valid_from='2026-01-01',
                           valid_until='2026-12-31', raw_feedback_refs=['answer:synthetic'],
                           content={'column': 'Code'}, scope=['field:order_number']))
    job = dict(question='列出本公司订单号', request_id='request-1', session_id='session-1',
               subject='user:a', department_id='pilot', company_scope='DEMO01',
               runtime=write(tmp_path / 'runtime.json', runtime),
               query_contract=write(tmp_path / 'contract.json', contract),
               knowledge_request=write(tmp_path / 'knowledge.json', knowledge),
               parameters={'org': 'DEMO01'}, output=str(tmp_path / 'output'), max_rows=1)
    path = tmp_path / 'job.json'
    write(path, job)
    return path, job, runtime, contract, knowledge, store, saved


class Client:
    def __init__(self, response=None, error=None):
        self.response = response or {'sql': SQL, 'pending': []}
        self.error = error
        self.calls = []

    def invoke(self, stage, instructions, payload, schema):
        self.calls.append((stage, instructions, deepcopy(payload), schema))
        if self.error:
            raise self.error
        return SimpleNamespace(data=deepcopy(self.response), usage={'input_tokens': 5})


def qa():
    # An explicit assertion makes the initial missing service an expected red test.
    assert importlib.util.find_spec('apps.data_qa.service'), 'shared QA service is not implemented'
    from apps.data_qa.service import run_job
    return run_job


def test_qa_uses_approved_shared_knowledge_and_real_gate_with_bounded_result(tmp_path):
    path, job, runtime, contract, knowledge, store, saved = setup_job(tmp_path)
    client = Client()
    seen = []
    def fetch(sql, limit):
        seen.append((sql, limit))
        assert "'DEMO01'" in sql and '@org' not in sql
        return [{'order_number': 'A'}, {'order_number': 'B'}]
    result = qa()(path, client=client, fetch=fetch)
    assert result['state'] == 'answered'
    assert result['snapshot']['rows'] == [['A']]
    assert result['snapshot']['complete'] is False
    assert result['business_approved'] is False
    assert seen[0][1] == 2
    assert result['knowledge_usage']['entries'][0]['sha256'] == saved['sha256']
    assert result['knowledge_usage']['used_at'].startswith('qa:')
    payload = client.calls[0][2]
    encoded = json.dumps(payload)
    assert payload['question'] == job['question']
    assert payload['knowledge']['entries'][0]['entry_id'] == 'orders'
    for secret in ['do-not-send-to-model', 'private-secret-profile', '192.0.2.1', 'reviewer']:
        assert secret not in encoded


def test_completed_duplicate_returns_exact_saved_result_without_calls(tmp_path):
    path, *_ = setup_job(tmp_path)
    client = Client()
    first = qa()(path, client=client, fetch=lambda sql, limit: [])
    second = qa()(path)
    assert second == first
    assert len(client.calls) == 1


def test_revoked_knowledge_is_absent_from_model_and_receipt(tmp_path):
    path, job, runtime, contract, knowledge, store, saved = setup_job(tmp_path)
    replacement = {k: v for k, v in saved.items() if k not in {'sha256', 'created_at'}}
    store.put(dict(replacement, version=2, status='revoked'))
    client = Client()
    result = qa()(path, client=client, fetch=lambda sql, limit: [])
    assert client.calls[0][2]['knowledge']['entries'] == []
    assert result['knowledge_usage'] is None


@pytest.mark.parametrize('response', [
    {'sql': SQL.split(' WHERE')[0], 'pending': []},
    {'sql': SQL.replace('o.Code AS order_number', "'fake' AS order_number"), 'pending': []},
    {'sql': 'DELETE FROM dbo.Orders', 'pending': []},
    {'sql': SQL, 'pending': [], 'runtime': {'password': 'attempt'}},
])
def test_model_cannot_change_frozen_contract_or_output_shape(tmp_path, response):
    path, *_ = setup_job(tmp_path)
    def never(*args):
        pytest.fail('rejected model output must never reach executor')
    result = qa()(path, client=Client(response), fetch=never)
    assert result['state'] == 'query_rejected'
    assert result['snapshot'] is None


def test_pending_model_answer_preserves_gap_without_fake_query(tmp_path):
    path, *_ = setup_job(tmp_path)
    result = qa()(path, client=Client({'sql': '', 'pending': ['缺少截止日口径']}),
                  fetch=lambda *args: pytest.fail('pending cannot execute'))
    assert result['state'] == 'pending'
    assert result['pending'] == ['缺少截止日口径']
    assert result['retrieval_status'] == 'not_retrieved'


@pytest.mark.parametrize('change', ['source', 'endpoint', 'registry', 'organization', 'department',
                                     'schema', 'knowledge_scope', 'parameter', 'unscoped'])
def test_trusted_context_mismatches_fail_before_model_or_fetch(tmp_path, change):
    path, job, runtime, contract, knowledge, *_ = setup_job(tmp_path)
    if change == 'source': runtime['source_id'] = 'other'
    if change == 'endpoint': runtime['expected_address'] = '192.0.2.2'
    if change == 'registry': runtime['resources'][0]['source_sha256'] = 'b' * 64
    if change == 'organization': knowledge['organization'] = 'DEMO02'
    if change == 'department': job['department_id'] = 'other'
    if change == 'schema': knowledge['schema_sha256'] = 'b' * 64
    if change == 'knowledge_scope': knowledge['scope'] = ['everything']
    if change == 'parameter': job['parameters']['org'] = 'DEMO02'
    if change == 'unscoped': contract['required_predicates'] = []
    write(Path(job['runtime']), runtime)
    write(Path(job['query_contract']), contract)
    write(Path(job['knowledge_request']), knowledge)
    write(path, job)
    client = Client()
    with pytest.raises((ValueError, PermissionError)):
        qa()(path, client=client, fetch=lambda *args: pytest.fail('context mismatch executed'))
    assert client.calls == []


def test_request_and_session_cannot_be_reused_by_another_subject(tmp_path):
    path, job, *_ = setup_job(tmp_path)
    qa()(path, client=Client(), fetch=lambda sql, limit: [])
    job['subject'] = 'user:b'
    write(path, job)
    with pytest.raises(PermissionError):
        qa()(path)
    job['request_id'] = 'request-2'
    write(path, job)
    with pytest.raises(PermissionError):
        qa()(path)


def test_same_request_cannot_change_question_or_contract(tmp_path):
    path, job, *_ = setup_job(tmp_path)
    qa()(path, client=Client(), fetch=lambda sql, limit: [])
    job['question'] = '改成所有公司'
    write(path, job)
    with pytest.raises(ValueError, match='binding|input'):
        qa()(path)


@pytest.mark.parametrize('phase', ['model', 'execution'])
def test_uncertain_attempt_is_persistent_and_never_automatically_replayed(tmp_path, phase):
    path, *_ = setup_job(tmp_path)
    client = Client(error=TimeoutError('private-secret') if phase == 'model' else None)
    def fetch(sql, limit):
        raise ConnectionError('private-secret')
    first = qa()(path, client=client, fetch=fetch)
    assert first['state'] == ('unknown_generation' if phase == 'model' else 'unknown_execution')
    second = qa()(path, client=Client(), fetch=lambda *args: pytest.fail('replayed SQL'))
    assert second == first
    assert 'private-secret' not in json.dumps(first)


def test_process_interruption_leaves_running_receipt_that_prevents_replay(tmp_path):
    path, *_ = setup_job(tmp_path)
    with pytest.raises(KeyboardInterrupt):
        qa()(path, client=Client(error=KeyboardInterrupt()), fetch=lambda *args: [])
    client = Client()
    result = qa()(path, client=client, fetch=lambda *args: pytest.fail('replayed SQL'))
    assert result['state'] == 'interrupted'
    assert client.calls == []


@pytest.mark.parametrize('active_phase', ['model', 'execution'])
def test_same_session_new_request_waits_without_model_or_execution(tmp_path, active_phase):
    path, job, *_ = setup_job(tmp_path)
    next_path = tmp_path / 'next-job.json'
    next_job = dict(job, request_id='request-2', question='另一个问题')
    write(next_path, next_job)
    waiting_client = Client()
    waiting = []

    def while_active():
        result = qa()(next_path, client=waiting_client,
                      fetch=lambda *args: pytest.fail('busy session executed another query'))
        waiting.append(result)
        assert result['state'] == 'session_busy'
        assert result['request_id'] == 'request-2'
        assert result['snapshot'] is None
        assert waiting_client.calls == []
        with sqlite3.connect(Path(job['output']) / 'qa.sqlite') as db:
            assert db.execute('SELECT count(*) FROM requests').fetchone()[0] == 1

    class ActiveClient(Client):
        def invoke(self, *args, **kwargs):
            if active_phase == 'model':
                while_active()
            return super().invoke(*args, **kwargs)

    def fetch(sql, limit):
        if active_phase == 'execution':
            while_active()
        return []

    first = qa()(path, client=ActiveClient(), fetch=fetch)
    assert first['state'] == 'answered'
    assert len(waiting) == 1
    # A busy response is not a reserved attempt: the caller can submit it once
    # the prior turn completes, using the same request ID and immutable inputs.
    second = qa()(next_path, client=waiting_client, fetch=lambda *args: [])
    assert second['state'] == 'answered'
    assert len(waiting_client.calls) == 1


def test_different_owned_sessions_can_run_while_another_session_is_active(tmp_path):
    path, job, *_ = setup_job(tmp_path)
    other_path = tmp_path / 'other-job.json'
    write(other_path, dict(job, request_id='other-request', session_id='session-2'))

    class ActiveClient(Client):
        def invoke(self, *args, **kwargs):
            other = qa()(other_path, client=Client(), fetch=lambda *args: [])
            assert other['state'] == 'answered'
            return super().invoke(*args, **kwargs)

    assert qa()(path, client=ActiveClient(), fetch=lambda *args: [])['state'] == 'answered'


def test_interrupted_turn_blocks_new_request_in_same_session(tmp_path):
    path, job, *_ = setup_job(tmp_path)
    with pytest.raises(KeyboardInterrupt):
        qa()(path, client=Client(error=KeyboardInterrupt()), fetch=lambda *args: [])
    write(path, dict(job, request_id='request-2'))
    client = Client()
    result = qa()(path, client=client, fetch=lambda *args: pytest.fail('interrupted session executed'))
    assert result['state'] == 'session_busy'
    assert client.calls == []


def test_live_access_requires_explicit_opt_in(tmp_path):
    path, *_ = setup_job(tmp_path)
    with pytest.raises(ValueError, match='live'):
        qa()(path)


def test_saved_result_tampering_is_rejected(tmp_path):
    path, job, *_ = setup_job(tmp_path)
    qa()(path, client=Client(), fetch=lambda sql, limit: [])
    with sqlite3.connect(Path(job['output']) / 'qa.sqlite') as db:
        db.execute("UPDATE requests SET result='{}'")
    with pytest.raises(ValueError, match='fingerprint'):
        qa()(path)


def test_approved_knowledge_conflict_is_pending_without_model_or_execution(tmp_path):
    path, job, runtime, contract, knowledge, store, saved = setup_job(tmp_path)
    other = {k: v for k, v in saved.items() if k not in {'sha256', 'created_at'}}
    store.put(dict(other, entry_id='conflicting', content={'column': 'OtherCode'}))
    client = Client()
    result = qa()(path, client=client, fetch=lambda *args: pytest.fail('conflict executed'))
    assert result['state'] == 'pending'
    assert 'order' in result['pending'][0]
    assert client.calls == []


def test_job_cli_routes_explicit_live_job_without_requiring_mock_question(monkeypatch, capsys, tmp_path):
    from apps.data_qa import __main__, service
    seen = []
    def run_job(path, **kwargs):
        seen.append((path, kwargs))
        return {'state': 'pending', 'pending': ['synthetic CLI check']}
    monkeypatch.setattr(service, 'run_job', run_job)
    monkeypatch.setattr(sys, 'argv', ['data_qa', '--job', str(tmp_path / 'job.json'), '--live'])
    __main__.main()
    assert seen == [(str(tmp_path / 'job.json'), {'live': True})]
    assert json.loads(capsys.readouterr().out)['state'] == 'pending'


def test_job_cli_without_live_fails_before_loading_private_configuration(monkeypatch, capsys):
    from apps.data_qa import __main__
    monkeypatch.setattr(sys, 'argv', ['data_qa', '--job', 'must-not-be-read.json'])
    with pytest.raises(SystemExit) as exc:
        __main__.main()
    assert exc.value.code == 2
    assert 'requires explicit --live' in capsys.readouterr().err
