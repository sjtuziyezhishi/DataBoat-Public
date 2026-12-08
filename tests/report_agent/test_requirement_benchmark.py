from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import pytest
from report_agent.evaluation.requirement_benchmark import evaluate_requirement_cases


def snapshot(rows=None):
    return {'columns':[{'name':'id','type':'integer'},{'name':'amount','type':'decimal'}],
        'rows':rows if rows is not None else [[1,'10'],[2,'20']], 'complete':True,'truncated':False}


def case(**changes):
    value=dict(case_id='synthetic',reference=snapshot(),candidate=snapshot(),usage={'input_tokens':3,'output_tokens':5},reference_snapshot_id='frozen1',candidate_snapshot_id='frozen1')
    value.update(changes)
    return value


def test_typed_values_and_association_are_distinct():
    result=evaluate_requirement_cases([case(candidate=snapshot([[2,'10'],[1,'20']]))])
    record=result['cases'][0]
    assert record['field_accuracy']['field_accuracy']==100
    assert record['whole_row']['state']=='failed'
    assert result['full_suite_pass_rate']==0
    assert result['usage']['total_tokens']==8
    assert not result['human_approved']


def test_missing_unmeasured_failed_are_separate():
    result=evaluate_requirement_cases([case(case_id='missing',candidate=None),case(case_id='incomparable',candidate_snapshot_id='other'),case(case_id='failed',candidate=snapshot([[1,'999']]))])
    assert [r['state'] for r in result['cases']]==['missing_candidate','not_comparable','failed']
    assert result['measured_cases']==1
    assert result['evaluation_coverage']==pytest.approx(1/3)
    assert result['mean_field_accuracy'] is None


@pytest.mark.parametrize('overrides',[dict(candidate=snapshot([]),reference=snapshot([])),dict(candidate=dict(snapshot(),truncated=True)),dict(candidate_snapshot_id=None)])
def test_empty_incomplete_and_missing_identity_no_pass(overrides):
    result=evaluate_requirement_cases([case(**overrides)])
    assert result['cases'][0]['state']=='not_comparable'
    assert result['mean_field_accuracy'] is None


def test_usage_unknown_not_zero_and_duplicate_ids_rejected():
    result=evaluate_requirement_cases([case(usage=None)])
    assert result['usage']['total_tokens'] is None
    assert result['usage']['measured_cases']==0
    with pytest.raises(ValueError):
        evaluate_requirement_cases([case(),case()])
    with pytest.raises(ValueError):
        evaluate_requirement_cases([case(usage={'input_tokens':-1,'output_tokens':0})])


def test_cli_only_writes_designated_file(tmp_path):
    source=tmp_path/'input.json';output=tmp_path/'summary.json'
    source.write_text(json.dumps({'cases':[case()]}),encoding='utf-8')
    cli=Path(__file__).resolve().parents[2]/'scripts/run_requirement_benchmark.py'
    completed=subprocess.run([sys.executable,str(cli),'--job',str(source),'--output',str(output)],capture_output=True,text=True)
    assert completed.returncode==0,completed.stderr
    assert json.loads(output.read_text(encoding='utf-8'))['full_suite_pass_rate']==1
    assert sorted(p.name for p in tmp_path.iterdir())==['input.json','summary.json']

def test_invalid_snapshot_is_recorded_without_stopping_other_cases():
    result=evaluate_requirement_cases([case(case_id='invalid',candidate='bad'),case(case_id='valid')])
    assert result['cases'][0]['state']=='invalid_snapshot'
    assert result['cases'][1]['state']=='passed'


def test_source_and_parameters_must_match():
    result=evaluate_requirement_cases([case(candidate=dict(snapshot(),source_id='different'))])
    assert result['cases'][0]['state']=='not_comparable'
