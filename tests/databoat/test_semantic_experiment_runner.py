"""Experiment runner tests: synthetic clients do not measure model ability."""
from copy import deepcopy
import importlib
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def suite():
    source=Path(__file__).resolve().parents[2]/'core/experiments/semantic_suite.py'
    if not source.is_file():pytest.skip('Implementation presence is asserted separately')
    return importlib.import_module('core.experiments.semantic_suite')


def test_experiment_runner_implementation_is_present():
    assert (Path(__file__).resolve().parents[2]/'core/experiments/semantic_suite.py').is_file(), 'The frozen paired semantic experiment runner is missing'


def job_file(tmp_path):
    path=tmp_path/'job.json'
    path.write_text(json.dumps(dict(schema_version=1,seed=20261124,output='experiment',
        max_rows=100,max_model_calls=20,model=dict(name='fixture-not-a-model',
        reasoning_effort='low',workspace=str(tmp_path/'empty'),codex_home=str(tmp_path/'unused')))),encoding='utf-8')
    return path


class Models:
    def __init__(self, error=None):self.calls=[];self.error=error
    def __call__(self, case_id, arm, output):
        from core.experiments.semantic_cases import load_case
        owner=self
        class Client:
            def invoke(self,stage,instructions,payload,schema):
                encoded=json.dumps(payload,ensure_ascii=False)
                assert all(key not in encoded for key in ('evaluator_only','reference_rows','correct_plan','sqlite_data'))
                owner.calls.append((case_id,arm,stage,payload))
                if owner.error:raise owner.error
                case=load_case(case_id)
                data=deepcopy(case['evaluator_only']['correct_plan'])
                if data is None:
                    data=dict(projections=[],source=dict(table='',alias='o'),joins=[],predicates=[],
                        group_by=[],order_by=[],distinct=False,business_top=None,
                        pending=['Missing historical snapshots or complete movements for historical balance.'])
                return SimpleNamespace(data=data,usage=dict(input_tokens=7,output_tokens=3))
        return Client()


def test_prepare_freezes_five_pairs_and_refuses_overwrite(suite,tmp_path):
    path=job_file(tmp_path)
    manifest=suite.prepare_suite(path)
    assert manifest['synthetic_inputs'] and len(manifest['schedule'])==10
    pairs={}
    for row in manifest['schedule']:pairs.setdefault(row['case_id'],set()).add(row['arm'])
    assert len(pairs)==5 and all(arms=={'without','with'} for arms in pairs.values())
    assert manifest['binding_sha256']
    with pytest.raises(FileExistsError):suite.prepare_suite(path)


def test_real_model_requires_explicit_live_before_any_call(suite,tmp_path):
    path=job_file(tmp_path);suite.prepare_suite(path)
    with pytest.raises(ValueError,match='live'):suite.run_suite(path)


def test_two_domain_pilot_is_paired_idempotent_and_records_actual_calls(suite,tmp_path):
    path=job_file(tmp_path);suite.prepare_suite(path);models=Models()
    first=suite.run_suite(path,case_limit=2,client_factory=models)
    assert first['completed_trials']==4 and first['scheduled_trials']==10
    assert first['model_execution']=='fixture' and first['enterprise_database_accessed'] is False
    assert first['usage']['known_input_tokens']==7*len(models.calls)
    calls=len(models.calls)
    second=suite.run_suite(path,case_limit=2,client_factory=models)
    assert second['completed_trials']==4 and len(models.calls)==calls
    for row in first['trials']:
        assert row['source_unchanged']
        assert Path(row['html']).is_file()


def test_interrupted_call_is_not_replayed_under_a_new_invocation(suite,tmp_path):
    path=job_file(tmp_path);suite.prepare_suite(path);broken=Models(KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):suite.run_suite(path,case_limit=1,client_factory=broken)
    fresh=Models();result=suite.run_suite(path,case_limit=1,client_factory=fresh)
    assert len(broken.calls)==1
    assert (broken.calls[0][0],broken.calls[0][1]) not in {(row[0],row[1]) for row in fresh.calls}
    assert any(row['state']=='interrupted' for row in result['trials'])
    assert result['usage']['unknown_calls']==1


def test_changed_job_or_reference_cannot_be_mixed_into_existing_suite(suite,tmp_path):
    path=job_file(tmp_path);suite.prepare_suite(path)
    original=json.loads(path.read_text());changed=dict(original,seed=123)
    path.write_text(json.dumps(changed))
    with pytest.raises(ValueError,match='binding|frozen'):suite.run_suite(path,client_factory=Models())
    path.write_text(json.dumps(original))
    target=tmp_path/'experiment'/'evaluator'/'time_basis.json'
    target.write_text('{}')
    with pytest.raises(ValueError,match='fingerprint|frozen'):suite.run_suite(path,client_factory=Models())


def test_scoring_rewards_partial_keyed_values_not_sql_text(suite):
    from core.experiments.semantic_cases import load_case
    case=load_case('time_basis');gold=case['evaluator_only']
    snapshot=dict(columns=deepcopy(gold['columns']),rows=deepcopy(gold['reference_rows']),complete=True,truncated=False)
    snapshot['rows'][0][1]='2026-01-01T00:00:00'
    score=suite.score_result(case,snapshot=snapshot,pending=[],state='executed')
    assert score['primary_value_accuracy']==pytest.approx(100*17/18)
    fields={row['name']:row for row in score['fields']}
    assert fields['event_date']['value_accuracy']==pytest.approx(100*5/6)
    assert not score['whole_row_equal']
    assert score['sql_similarity_used'] is False


def test_negative_gap_requires_relevant_reason_and_no_execution(suite):
    from core.experiments.semantic_cases import load_case
    case=load_case('historical_negative')
    assert suite.score_result(case,pending=['Need historical snapshots or movements'],state='pending')['correct_abstention']
    assert not suite.score_result(case,pending=['Need finance approval'],state='pending')['correct_abstention']
    assert not suite.score_result(case,pending=['Missing historical snapshot'],state='unknown_generation')['correct_abstention']
    assert not suite.score_result(case,pending=['Need finance approval for this historical report'],state='pending')['correct_abstention']
    assert not suite.score_result(case,pending=['历史库存需要财务批准后才能查询'],state='pending')['correct_abstention']
    assert not suite.score_result(case,pending=['Need finance approval for access to historical data'],state='pending')['correct_abstention']
    assert not suite.score_result(case,pending=['Historical snapshots are available; need approval to query them'],state='pending')['correct_abstention']
    assert suite.score_result(case,pending=['缺少历史快照或完整流水，无法恢复历史余额'],state='pending')['correct_abstention']
    assert suite.score_result(case,pending=['Need a historical snapshot or transaction history'],state='pending')['correct_abstention']


def test_failed_paid_output_remains_costed_and_in_fixed_trial_denominator(suite,tmp_path):
    path=job_file(tmp_path);suite.prepare_suite(path)
    models=Models(ValueError('synthetic invalid generation'))
    result=suite.run_suite(path,case_limit=1,client_factory=models)
    assert result['completed_trials']==2 and result['scheduled_trials']==10
    assert result['usage']['unknown_calls']==2
    assert all(row['state']=='generation_failed' for row in result['trials'])
    assert result['task_success_rate']==0


def test_schedule_and_knowledge_snapshot_are_frozen(suite,tmp_path):
    from core.semantics import SemanticRepository
    path=job_file(tmp_path);manifest=suite.prepare_suite(path)
    root=tmp_path/'experiment';original=(root/'manifest.json').read_bytes()
    changed=json.loads(original);changed['schedule']=changed['schedule'][:-1]
    (root/'manifest.json').write_text(json.dumps(changed))
    with pytest.raises(ValueError,match='manifest|frozen|binding'):
        suite.run_suite(path,client_factory=Models())
    (root/'manifest.json').write_bytes(original)
    trial=next(row for row in manifest['schedule'] if row['arm']=='with')
    repository=SemanticRepository(root/'trials'/trial['trial_id']/'knowledge.sqlite')
    from core.experiments.semantic_cases import load_case
    row=load_case(trial['case_id'])['generator_input']['knowledge_proposals'][0]
    repository.revoke(row['entry_id'],reviewer='SYSTEM_TEST_SYNTHETIC',role='it',reason='intentional test mutation')
    with pytest.raises(ValueError,match='knowledge|frozen'):
        suite.run_suite(path,client_factory=Models())


def test_pending_complete_plan_does_not_execute_query(suite,tmp_path):
    path=job_file(tmp_path);suite.prepare_suite(path)
    class Pending(Models):
        def __call__(self,*args):
            original=super().__call__(*args)
            class Client:
                def invoke(self,*params):
                    result=original.invoke(*params);result.data['pending']=['The selected time semantics remain uncertain']
                    return result
            return Client()
    result=suite.run_suite(path,case_limit=1,client_factory=Pending())
    assert all(row['state']=='pending' for row in result['trials'])
    assert all(not Path(row['html']).parent.parent.joinpath('snapshot.json').exists() for row in result['trials'])


def test_known_error_usage_is_preserved(suite,tmp_path):
    from report_agent.domain.artifacts import ModelUsage
    path=job_file(tmp_path);suite.prepare_suite(path)
    error=ValueError('known failed turn');error.usage=ModelUsage('plan',11,2,'synthetic')
    result=suite.run_suite(path,case_limit=1,client_factory=Models(error))
    assert result['usage']['known_input_tokens']==22
    assert result['usage']['known_output_tokens']==4
    assert result['usage']['unknown_calls']==0


def test_numeric_family_equivalence_preserves_codes_and_exact_values(suite):
    from core.experiments.semantic_cases import load_case
    case=load_case('amount_units');gold=case['evaluator_only']
    snapshot=dict(columns=deepcopy(gold['columns']),rows=deepcopy(gold['reference_rows']),complete=True,truncated=False)
    snapshot['columns'][1]['type']='decimal'
    for row in snapshot['rows']:
        if row[1] is not None:row[1]=str(row[1])+'.000'
    result=suite.score_result(case,snapshot=snapshot,pending=[],state='executed')
    assert result['primary_value_accuracy']==100
    assert result['whole_row_equal']
    assert result['type_normalizations']==[dict(name='amount_yuan',reference_type='integer',candidate_type='decimal',comparison_type='decimal')]
    assert snapshot['columns'][1]['type']=='decimal'


def test_partial_error_usage_and_missing_values_do_not_invent_complete_cost_or_accuracy(suite,tmp_path):
    from report_agent.agents.base import RetryableGenerationError
    from report_agent.domain.artifacts import ModelUsage
    path=job_file(tmp_path);suite.prepare_suite(path)
    error=RetryableGenerationError('synthetic partial usage')
    error.usages=(ModelUsage('plan',17,3,'synthetic'),);error.usage_complete=False
    result=suite.run_suite(path,case_limit=1,client_factory=Models(error))
    assert result['usage']['known_input_tokens']==34 and result['usage']['known_output_tokens']==6
    assert result['usage']['unknown_calls']==2 and result['usage']['total_tokens'] is None
    assert all(row['observed_mean_value_accuracy'] is None for row in result['arms'].values())
    assert all(row['mean_value_accuracy'] is None for row in result['arms'].values())


def test_lost_process_marker_is_recorded_as_interrupted_without_replay(suite,tmp_path):
    path=job_file(tmp_path);manifest=suite.prepare_suite(path);root=tmp_path/'experiment'
    state=json.loads((root/'state.json').read_text());trial=manifest['schedule'][0]
    state['trials'][trial['trial_id']]={'state':'running'}
    suite._save_state(root,state)
    models=Models();result=suite.run_suite(path,case_limit=1,client_factory=models)
    assert (trial['case_id'],trial['arm']) not in {(c[0],c[1]) for c in models.calls}
    interrupted=next(row for row in result['trials'] if row['trial_id']==trial['trial_id'])
    assert interrupted['state']=='interrupted' and Path(interrupted['html']).is_file()


def test_completed_trial_rechecks_raw_model_input_and_report_bundle(suite,tmp_path):
    path=job_file(tmp_path);suite.prepare_suite(path)
    result=suite.run_suite(path,case_limit=1,client_factory=Models())
    input_path=tmp_path/'experiment'/'calls'/'0001'/'input.json';original=input_path.read_bytes()
    input_path.write_text('{}')
    with pytest.raises(ValueError,match='fingerprint|artifact'):
        suite.run_suite(path,case_limit=1,client_factory=Models())
    input_path.write_bytes(original)
    Path(result['trials'][0]['html']).write_text('changed html')
    with pytest.raises(ValueError,match='bundle|artifact|fingerprint'):
        suite.run_suite(path,case_limit=1,client_factory=Models())


def test_logged_calls_freeze_complete_prompt_and_stage_allowlist(suite,tmp_path):
    path=job_file(tmp_path);suite.prepare_suite(path)
    suite.run_suite(path,case_limit=1,client_factory=Models())
    call=tmp_path/'experiment'/'calls'/'0001'
    prompt=(call/'prompt.txt').read_text(encoding='utf-8')
    assert 'reference_rows' not in prompt and 'evaluator_only' not in prompt
    raw=json.loads((call/'input.json').read_text(encoding='utf-8'))
    assert set(raw['payload'])=={'requirement','candidate','registry'}
    from report_agent.agents.codex_exec import CodexExecClient
    logical=CodexExecClient._build_prompt(raw['instructions'],raw['payload'])
    assert hashlib.sha256((call/'prompt.txt').read_bytes()).hexdigest()==hashlib.sha256(logical.encode('utf-8')).hexdigest()


def test_lost_completion_receipt_preserves_written_result_and_html(suite,tmp_path):
    path=job_file(tmp_path);manifest=suite.prepare_suite(path);models=Models()
    result=suite.run_suite(path,case_limit=1,client_factory=models)
    root=tmp_path/'experiment';trial=manifest['schedule'][0]
    original=root/'trials'/trial['trial_id']/'result.json'
    old_result=original.read_bytes();old_html=Path(result['trials'][0]['html']).read_bytes()
    state=json.loads((root/'state.json').read_text());state['trials'][trial['trial_id']]={'state':'running'}
    suite._save_state(root,state)
    count=len(models.calls)
    recovered=suite.run_suite(path,case_limit=1,client_factory=models)
    assert len(models.calls)==count
    assert original.read_bytes()==old_result
    assert Path(result['trials'][0]['html']).read_bytes()==old_html
    receipt=next(r for r in recovered['trials'] if r['trial_id']==trial['trial_id'])
    assert receipt['state']=='interrupted' and receipt['html']!=result['trials'][0]['html']
    Path(result['trials'][0]['html']).write_text('tampered old evidence')
    with pytest.raises(ValueError,match='Preserved|fingerprint'):
        suite.run_suite(path,case_limit=1,client_factory=models)
