"""E4 software checks inject fixture clients, never a real model or enterprise DB."""
from copy import deepcopy
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


def runner():
    source = Path(__file__).resolve().parents[2] / 'scripts/run_semantic_feedback_experiment.py'
    assert source.is_file(), 'The E4 feedback experiment script is missing'
    return importlib.import_module('scripts.run_semantic_feedback_experiment')


def hashes(root):
    import hashlib
    return {str(path.relative_to(root)):hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob('*') if path.is_file()}


@pytest.fixture
def parent(tmp_path, request):
    from core.experiments import semantic_suite as suite
    from core.experiments.semantic_cases import load_case
    path = tmp_path / 'suite-job.json'
    path.write_text(json.dumps(dict(schema_version=1, seed=20261124, output='e2', max_rows=100,
        max_model_calls=20, model=dict(name='fixture-not-a-model', reasoning_effort='low',
            workspace=str(tmp_path / 'unused'), codex_home=str(tmp_path / 'unused-home')))), encoding='utf8')
    manifest = suite.prepare_suite(path)

    def clients(case_id, arm, directory):
        class Client:
            def invoke(self, stage, instructions, payload, schema):
                if getattr(request, 'param', None) == 'failed' and case_id == 'time_basis' and arm == 'without':
                    raise ValueError('SYSTEM_TEST_SYNTHETIC R0 failed before producing a proposal')
                plan = deepcopy(load_case(case_id)['evaluator_only']['correct_plan'])
                if case_id == 'time_basis' and arm == 'without':
                    plan['projections'][1]['expression'] = 'o.D2'
                return SimpleNamespace(data=plan, usage=dict(input_tokens=7, output_tokens=3))
        return Client()

    suite.run_suite(path, case_limit=manifest['case_order'].index('time_basis') + 1, client_factory=clients)
    return path, tmp_path / 'e2'


class Client:
    def __init__(self, *, error=None, pending=False, repair=False):
        self.calls = []
        self.error, self.pending, self.repair = error, pending, repair

    def invoke(self, stage, instructions, payload, schema):
        from core.experiments.semantic_cases import load_case
        self.calls.append(deepcopy(payload))
        encoded = json.dumps(payload)
        assert all(key not in encoded for key in ('evaluator_only','reference_rows','correct_plan','sqlite_data'))
        if self.error:
            raise self.error
        plan = deepcopy(load_case('time_basis')['evaluator_only']['correct_plan'])
        if self.pending:
            plan['pending'] = ['SYSTEM_TEST_SYNTHETIC unresolved business decision']
        if self.repair and len(self.calls) == 1:
            plan['projections'] = plan['projections'][:-1]
        return SimpleNamespace(data=plan, usage=dict(input_tokens=11, output_tokens=4))


def test_prepare_is_fresh_model_free_and_freezes_parent_feedback_and_new_scope(parent, tmp_path, monkeypatch):
    module = runner()
    job, original = parent
    before = hashes(original)
    monkeypatch.setattr(module, '_client', lambda *args:pytest.fail('prepare cannot construct a real model client'))
    output = tmp_path / 'e4'
    manifest = module.prepare_feedback_experiment(job, output)
    assert manifest['experiment_id'] == 'E4' and manifest['synthetic_inputs'] is True
    assert manifest['max_model_calls'] == 2 and manifest['approval_inherited'] is False
    assert manifest['parent_candidate_sha256'] != manifest['candidate_sha256']
    requirement = json.loads((output / 'r2/requirement.json').read_text(encoding='utf8'))
    assert requirement['revision_id'] == 'r2' and requirement['parent_revision_id'] == 'r1'
    candidate = json.loads((output / 'r2/candidate.json').read_text(encoding='utf8'))
    assert len(candidate['knowledge_entries']) == 1 and candidate['knowledge_entries'][0]['version'] == 2
    feedback = json.loads((output / 'feedback.json').read_text(encoding='utf8'))
    from core.experiments.semantic_cases import load_case
    assert feedback['instruction'] == load_case('time_basis')['generator_input']['prior_feedback']['instruction']
    assert feedback['origin'] == 'SYSTEM_TEST_SYNTHETIC' and feedback['business_approved'] is False
    assert not {'score','reference_rows','correct_plan','sql'} & set(feedback)
    assert list((output / 'original/calls').glob('*/prompt.txt'))
    assert hashes(original) == before
    with pytest.raises(FileExistsError):
        module.prepare_feedback_experiment(job, output)
    assert hashes(original) == before


def test_r2_real_planner_path_uses_feedback_scores_and_renders_without_touching_e2(parent, tmp_path):
    module = runner()
    job, original = parent
    output = tmp_path / 'e4'
    module.prepare_feedback_experiment(job, output)
    before = hashes(original)
    client = Client()
    result = module.run_feedback_experiment(output, client=client)
    assert result['state'] == 'executed' and result['model_execution'] == 'fixture'
    assert result['score_after']['primary_value_accuracy'] == 100
    assert result['score_before']['primary_value_accuracy'] < 100
    assert result['primary_value_accuracy_delta'] > 0
    assert result['parent_candidate_sha256'] != result['candidate_sha256']
    assert result['parent_bundle_sha256'] != result['bundle_sha256']
    assert result['knowledge_use_receipt']['entries'] == result['knowledge_versions']
    assert result['approval_inherited'] is False and result['business_approved'] is False
    assert result['usage']['total_calls'] == 1 and result['usage']['total_tokens'] == 15
    assert Path(result['html']).is_file() and result['source_unchanged'] is True
    assert client.calls[0]['candidate']['knowledge_entries']
    assert hashes(original) == before
    never = Client(error=AssertionError('completed attempt must not replay'))
    assert module.run_feedback_experiment(output, client=never) == result and not never.calls
    assert hashes(original) == before


def test_default_run_requires_live_and_rejects_frozen_input_changes(parent, tmp_path, monkeypatch):
    module = runner()
    job, _ = parent
    output = tmp_path / 'e4'
    module.prepare_feedback_experiment(job, output)
    monkeypatch.setattr(module, '_client', lambda *args:pytest.fail('no authorized model construction'))
    with pytest.raises(ValueError, match='live'):
        module.run_feedback_experiment(output)
    (output / 'feedback.json').write_text('{}')
    with pytest.raises(ValueError, match='fingerprint|frozen'):
        module.run_feedback_experiment(output, client=Client())


def test_pending_does_not_query_and_still_keeps_warning_html_and_score(parent, tmp_path, monkeypatch):
    module = runner()
    output = tmp_path / 'e4'
    module.prepare_feedback_experiment(parent[0], output)
    monkeypatch.setattr(module, 'execute_query', lambda *args:pytest.fail('pending plan must not execute'))
    result = module.run_feedback_experiment(output, client=Client(pending=True))
    assert result['state'] == 'pending' and result['snapshot_sha256'] is None
    assert result['score_after']['primary_value_accuracy'] == 0
    assert result['score_after']['measured_value_accuracy'] is None
    assert Path(result['html']).is_file() and result['pending']


def test_failed_usage_and_interruption_never_replay(parent, tmp_path):
    from report_agent.agents.base import RetryableGenerationError
    from report_agent.domain.artifacts import ModelUsage
    module = runner()
    output = tmp_path / 'e4'
    module.prepare_feedback_experiment(parent[0], output)
    error = RetryableGenerationError('SYSTEM_TEST_SYNTHETIC uncertain call')
    error.usages = (ModelUsage('requirements_plan', 19, 5, 'fixture'),)
    error.usage_complete = False
    client = Client(error=error)
    result = module.run_feedback_experiment(output, client=client)
    assert result['state'] == 'unknown_generation' and result['usage']['unknown_calls'] == 1
    assert result['usage']['known_input_tokens'] == 19 and result['usage']['known_output_tokens'] == 5
    assert result['usage']['total_tokens'] is None
    assert module.run_feedback_experiment(output, client=Client()) == result and len(client.calls) == 1


def test_only_one_bounded_repair_is_logged_and_all_tokens_count(parent, tmp_path):
    module = runner()
    output = tmp_path / 'e4'
    module.prepare_feedback_experiment(parent[0], output)
    client = Client(repair=True)
    result = module.run_feedback_experiment(output, client=client)
    assert result['state'] == 'executed' and len(client.calls) == result['usage']['total_calls'] == 2
    assert result['usage']['total_tokens'] == 30
    state = json.loads((output / 'state.json').read_text(encoding='utf8'))
    assert [row['stage'] for row in state['calls']] == ['requirements_plan','requirements_plan_repair']


def test_lost_owner_and_completed_artifact_tampering_are_not_replayed(parent, tmp_path):
    from core.experiments.semantic_suite import _save_state
    module = runner()
    output = tmp_path / 'e4'
    module.prepare_feedback_experiment(parent[0], output)
    state = json.loads((output / 'state.json').read_text(encoding='utf8'))
    state['phase'] = 'running'
    _save_state(output, state)
    client = Client()
    result = module.run_feedback_experiment(output, client=client)
    assert result['state'] == 'interrupted' and not client.calls
    Path(result['html']).write_text('tampered')
    with pytest.raises(ValueError, match='bundle|fingerprint|artifact'):
        module.run_feedback_experiment(output, client=client)
    assert not client.calls


def test_actual_interrupted_call_keeps_usage_unknown_and_cannot_replay(parent, tmp_path):
    module = runner()
    output = tmp_path / 'e4'
    module.prepare_feedback_experiment(parent[0], output)
    client = Client(error=KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        module.run_feedback_experiment(output, client=client)
    never = Client()
    result = module.run_feedback_experiment(output, client=never)
    assert result['state'] == 'interrupted' and len(client.calls) == 1 and not never.calls
    assert result['usage']['unknown_calls'] == 1 and result['usage']['total_tokens'] is None


def test_no_improvement_is_archived_as_a_completed_revision(parent, tmp_path):
    module = runner()
    output = tmp_path / 'e4'
    module.prepare_feedback_experiment(parent[0], output)

    class Unimproved(Client):
        def invoke(self, *arguments):
            response = super().invoke(*arguments)
            response.data['projections'][1]['expression'] = 'o.D2'
            return response

    result = module.run_feedback_experiment(output, client=Unimproved())
    assert result['state'] == 'executed' and result['primary_value_accuracy_delta'] == 0
    assert result['score_after']['primary_value_accuracy'] == result['score_before']['primary_value_accuracy'] < 100
    assert (output / 'result.json').is_file() and Path(result['html']).is_file()


def test_parent_original_prompt_change_stops_before_model_and_cli_is_prepare_only(parent, tmp_path, monkeypatch, capsys):
    module = runner()
    output = tmp_path / 'e4'
    monkeypatch.setattr(module, '_client', lambda *args:pytest.fail('no real model in an offline test'))
    assert module.main(['--suite-job', str(parent[0]), '--output', str(output), '--prepare']) == 0
    assert json.loads(capsys.readouterr().out)['experiment_id'] == 'E4'
    manifest = json.loads((output / 'manifest.json').read_text(encoding='utf8'))
    prompt = Path(next(path for path in manifest['parent_files'] if path.endswith('prompt.txt')))
    prompt.write_text('SYSTEM_TEST_SYNTHETIC tampered parent prompt')
    client = Client()
    with pytest.raises(ValueError, match='fingerprint|artifact'):
        module.run_feedback_experiment(output, client=client)
    assert not client.calls


def test_live_default_client_cannot_relabel_a_fixture_baseline_as_real(parent, tmp_path, monkeypatch):
    module = runner()
    output = tmp_path / 'e4'
    module.prepare_feedback_experiment(parent[0], output)
    monkeypatch.setattr(module, '_client', lambda *args:pytest.fail('fixture baseline cannot invoke a real client'))
    with pytest.raises(ValueError, match='live E2 baseline'):
        module.run_feedback_experiment(output, live=True)


def test_prepare_rejects_a_rehashed_parent_candidate_that_was_not_used_for_r0(parent, tmp_path):
    from report_agent.requirements.contracts import artifact_hash
    module = runner()
    candidate_path = parent[1] / 'trials/time_basis--without/candidate.json'
    candidate = json.loads(candidate_path.read_text(encoding='utf8'))
    candidate['knowledge_context']['on_date'] = '2026-11-25'
    candidate['sha256'] = artifact_hash(candidate)
    candidate_path.write_text(json.dumps(candidate), encoding='utf8')
    with pytest.raises(ValueError, match='candidate|binding'):
        module.prepare_feedback_experiment(parent[0], tmp_path / 'e4')
    assert not (tmp_path / 'e4').exists()


@pytest.mark.parametrize('parent', ['failed'], indirect=True)
def test_failed_r0_without_proposal_cannot_substitute_a_rehashed_candidate(parent, tmp_path):
    from report_agent.requirements.contracts import artifact_hash
    module = runner()
    original = parent[1] / 'trials/time_basis--without'
    assert not (original / 'proposal.json').exists()
    path = original / 'candidate.json'
    candidate = json.loads(path.read_text(encoding='utf8'))
    candidate['fields'][0]['alternatives'][0]['label'] = 'SYSTEM_TEST_SYNTHETIC substituted candidate'
    candidate['sha256'] = artifact_hash(candidate)
    path.write_text(json.dumps(candidate), encoding='utf8')
    with pytest.raises(ValueError, match='candidate|binding'):
        module.prepare_feedback_experiment(parent[0], tmp_path / 'e4')
    assert not (tmp_path / 'e4').exists()


@pytest.mark.parametrize('parent', ['failed'], indirect=True)
def test_failed_r0_keeps_its_original_candidate_and_unknown_baseline_evidence(parent, tmp_path):
    module = runner()
    before = hashes(parent[1])
    manifest = module.prepare_feedback_experiment(parent[0], tmp_path / 'e4')
    assert manifest['parent_candidate_sha256'] and hashes(parent[1]) == before


def test_repeated_recovery_keeps_and_checks_every_prior_result_and_html(parent, tmp_path):
    from core.experiments.semantic_suite import _save_state
    module = runner()
    output = tmp_path / 'e4'
    module.prepare_feedback_experiment(parent[0], output)
    first = module.run_feedback_experiment(output, client=Client())
    original_result = (output / 'result.json').read_bytes()

    def lose_owner():
        state = json.loads((output / 'state.json').read_text(encoding='utf8'))
        state.update(phase='running_model')
        state.pop('result_sha256', None)
        state.pop('result_file', None)
        _save_state(output, state)

    lose_owner()
    never = Client()
    recovery = module.run_feedback_experiment(output, client=never)
    state = json.loads((output / 'state.json').read_text(encoding='utf8'))
    recovery_file = output / state['result_file']
    recovered_bytes = recovery_file.read_bytes()
    recovered_html = Path(recovery['html']).read_bytes()
    assert recovery['state'] == 'interrupted' and not never.calls
    lose_owner()
    second = module.run_feedback_experiment(output, client=never)
    assert second['state'] == 'interrupted' and second['html'] != recovery['html'] and not never.calls
    assert (output / 'result.json').read_bytes() == original_result
    assert recovery_file.read_bytes() == recovered_bytes and Path(recovery['html']).read_bytes() == recovered_html
    assert second['preserved_artifacts']
    Path(first['html']).write_text('SYSTEM_TEST_SYNTHETIC altered old HTML', encoding='utf8')
    with pytest.raises(ValueError, match='preserved|artifact|fingerprint'):
        module.run_feedback_experiment(output, client=never)
    assert not never.calls
