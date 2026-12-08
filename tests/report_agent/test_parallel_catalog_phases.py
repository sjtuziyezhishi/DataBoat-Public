"""Fresh generations stop before evaluator inventory audit and resume once."""
import os
import sys
import threading
import time
from pathlib import Path

import pytest

from report_agent.evaluation.parallel_catalog import run_parallel
from report_agent.evaluation.result_job import read,write,digest


def setup(tmp_path):
    source=tmp_path/'source.cpt';source.write_text('<WorkBook/>')
    write(tmp_path/'transport.json',{})
    evaluator=tmp_path/'evaluation.json';write(evaluator,{'not_read_before_barrier':True})
    case_runner=tmp_path/'frozen-source/scripts/run_catalog_benchmark.py'
    case_runner.parent.mkdir(parents=True);case_runner.write_text('# synthetic pinned formal entry\n')
    job={'output':str(tmp_path/'run'),'transport_config':str(tmp_path/'transport.json'),
        'runtime':{'table_budget':20,'max_schema_records':5000,'query_scope_mode':'report_business_scope_v1'},
        'max_workers':3,'case_timeout_seconds':10,
        'case_runner':{'script':str(case_runner),'sha256':digest(case_runner)},
        'cases':[{'case_id':'case'+str(i),'name':'synthetic','source_cpt':str(source),
            'source_sha256':digest(source),'evaluation_job':str(evaluator)} for i in range(4)]}
    path=tmp_path/'batch.json';write(path,job)
    return path,job


def runner(calls,*,fail_case=None):
    lock=threading.Lock();state={'active':0,'peak':0}
    def run(command,log,timeout):
        child=read(command[command.index('--job')+1]);phase=command[-1]
        assert 'case_runner' not in child
        case=child['cases'][0]['case_id'];out=Path(child['output'])
        with lock:
            calls.append((case,phase,command[1]));state['active']+=1;state['peak']=max(state['peak'],state['active'])
        time.sleep(.03)
        if phase=='generate':
            out.mkdir();(out/case).mkdir();delivery=out/case/'delivery.cpt';delivery.write_text('<WorkBook/>')
            write(out/'progress.json',{'generation_complete':True,'cases':[{'case_id':case,
                'generation_state':'partial','delivered_file':str(delivery),'delivered_sha256':digest(delivery)}]})
        else:
            packet=read(out/'progress.json');packet['cases'][0].update(field_accuracy=0,
                primary_metric='value_overlap_accuracy',primary_score=25,
                field_score={'correct_fields':0,'expected_fields':2})
            write(out/'progress.json',packet)
        with lock:state['active']-=1
        return {'state':'failed' if case==fail_case else 'complete','returncode':1 if case==fail_case else 0,
            'alive':False,'cleanup_verified':True,'pid':999999997,'command_pid':999999996}
    run.state=state
    return run


def test_generate_stops_with_three_workers_and_same_frozen_source_resumes(tmp_path):
    path,job=setup(tmp_path);calls=[];run=runner(calls)
    generated=run_parallel(path,phase='generate',runner=run)
    assert generated['phase']=='generation_complete'
    assert run.state['peak']==3 and {p for _,p,_ in calls}=={'generate'}
    assert all(script==job['case_runner']['script'] for _,_,script in calls)
    assert not list(Path(job['output']).rglob('evaluate.log'))
    checkpoint=Path(job['output'])/'generation-checkpoint.json';old=digest(checkpoint)
    # Evaluator-only contents are audited/updated at the unchanged paths. They
    # are not source generation inputs or a reason to regenerate an answer.
    write(tmp_path/'evaluation.json',{'audited_actual_new_candidate_interfaces':True})
    evaluated=run_parallel(path,phase='evaluate',runner=run)
    assert evaluated['phase']=='complete' and digest(checkpoint)==old
    assert [p for _,p,_ in calls].count('generate')==4
    assert [p for _,p,_ in calls].count('evaluate')==4
    assert evaluated['primary_scored_cases']==4
    assert evaluated['primary_metric']=='value_overlap_accuracy'
    assert evaluated['mean_primary_score']==25
    assert evaluated['mean_observed_field_accuracy']==0
    with pytest.raises(FileExistsError):run_parallel(path,phase='evaluate',runner=run)


@pytest.mark.parametrize('bad',['job','source','runner','child','delivery','progress','cleanup','alive',pytest.param('pid',marks=pytest.mark.skipif(not sys.platform.startswith('linux'),reason='Actual live PID checks use Linux procfs')),'inventory'])
def test_evaluate_validates_entire_generation_before_dispatch(tmp_path,bad):
    path,job=setup(tmp_path);calls=[]
    run_parallel(path,phase='generate',runner=runner(calls))
    output=Path(job['output']);checkpoint=read(output/'generation-checkpoint.json')
    if bad=='job':
        job['runtime']['query_scope_mode']='bounded_query_v1';write(path,job)
    if bad=='source':Path(job['cases'][0]['source_cpt']).write_text('changed')
    if bad=='runner':Path(job['case_runner']['script']).write_text('changed')
    if bad=='child':Path(checkpoint['cases'][-1]['job']).write_text('{}')
    if bad=='delivery':
        packet=read(Path(checkpoint['cases'][-1]['output'])/'progress.json')
        Path(packet['cases'][0]['delivered_file']).write_text('changed')
    if bad=='progress':(Path(checkpoint['cases'][-1]['output'])/'progress.json').write_text('{}')
    if bad in {'cleanup','alive','pid','inventory'}:
        if bad=='cleanup':checkpoint['cases'][-1]['generation_process']['cleanup_verified']=False
        if bad=='alive':checkpoint['cases'][-1]['generation_process']['alive']=True
        if bad=='pid':checkpoint['cases'][-1]['generation_process']['pid']=os.getpid()
        if bad=='inventory':checkpoint['cases'].pop()
        write(output/'generation-checkpoint.json',checkpoint)
    before=list(calls)
    with pytest.raises((ValueError,FileNotFoundError)):
        run_parallel(path,phase='evaluate',runner=runner(calls))
    assert calls==before


def test_failed_clean_generation_retains_case_but_never_restarts_it(tmp_path):
    path,job=setup(tmp_path);calls=[];run=runner(calls,fail_case='case1')
    run_parallel(path,phase='generate',runner=run)
    result=run_parallel(path,phase='evaluate',runner=run)
    assert ('case1','evaluate',job['case_runner']['script']) not in calls
    assert len(calls)==7 and result['scheduled_cases']==4
    assert result['cases'][1]['primary_score'] is None


def test_fresh_phase_refuses_replay_mode_and_invalid_phase(tmp_path):
    path,job=setup(tmp_path);job['replay_from']={'progress_file':'not-read','sha256':'0'*64};write(path,job)
    with pytest.raises(ValueError,match='replay_from'):run_parallel(path,phase='generate',runner=runner([]))
    with pytest.raises(ValueError,match='Invalid phase'):run_parallel(path,phase='other')
    assert not Path(job['output']).exists()


def test_evaluate_without_generation_dispatches_nothing(tmp_path):
    path,job=setup(tmp_path)
    with pytest.raises(FileNotFoundError):run_parallel(path,phase='evaluate',runner=runner([]))
