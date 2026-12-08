"""Frozen generation replay is explicit, complete-inventory and model-free."""
import os
import sys
from pathlib import Path
import pytest
from report_agent.evaluation.parallel_catalog import run_parallel
from report_agent.evaluation.result_job import read,write,digest


def fixture(tmp_path):
    source=tmp_path/'source.cpt';source.write_text('<WorkBook/>')
    delivery=tmp_path/'delivery.cpt';delivery.write_bytes(source.read_bytes())
    transport=tmp_path/'transport.json';write(transport,{})
    evaluation=tmp_path/'eval.json';write(evaluation,{})
    cases=[{'case_id':'a','name':'case','source_cpt':str(source),'source_sha256':digest(source),'evaluation_job':str(evaluation)}]
    old_job=tmp_path/'old-job.json';write(old_job,{'cases':cases})
    old_output=tmp_path/'old-run';old_output.mkdir()
    write(old_output/'progress.json',{'generation_complete':True,'cases':[{'case_id':'a','delivered_file':str(delivery),'delivered_sha256':digest(delivery),'generation_state':'partial','evaluation':{'state':'old'},'field_score':{'expected_fields':99},'field_accuracy':100,'score':100}]})
    old_progress=tmp_path/'old-progress.json'
    old={'phase':'complete','scheduled_cases':1,'cases':[{'case_id':'a','job':str(old_job),'job_sha256':digest(old_job),
        'output':str(old_output),'generation_process':{'state':'complete','alive':False,'cleanup_verified':True,'pid':999999999}}]}
    write(old_progress,old)
    job={'output':str(tmp_path/'new-run'),'transport_config':str(transport),'max_workers':3,
        'runtime':{},'cases':cases,'replay_from':{'progress_file':str(old_progress),'sha256':digest(old_progress)}}
    path=tmp_path/'job.json';write(path,job)
    return path,old_progress,old,delivery


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='Actual frozen process checks require Linux procfs')
def test_frozen_replay_runs_evaluation_only_and_preserves_original(tmp_path):
    path,old_progress,old,delivery=fixture(tmp_path);prior=digest(old_progress);calls=[]
    def runner(command,log,timeout):
        calls.append(command[-1]);child=read(command[command.index('--job')+1]);out=Path(child['output'])
        packet=read(out/'progress.json');assert packet['frozen_generation_replay']['new_model_calls']==0
        assert packet['cases'][0]['delivered_file']==str(delivery)
        assert (out/child['cases'][0]['case_id']).is_dir()
        assert not {'evaluation','field_score','field_accuracy','score'} & packet['cases'][0].keys()
        return {'state':'complete','returncode':0,'alive':False,'cleanup_verified':True}
    result=run_parallel(path,runner=runner)
    assert calls==['evaluate'] and digest(old_progress)==prior
    assert result['cases'][0]['generation_process']['generation_reused'] is True
    assert read(tmp_path/'new-run/frozen-generation-replay.json')['all_generation_processes_absent'] is True


@pytest.mark.parametrize('bad',['live','hash','inventory','delivery','not_terminal'])
@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='Actual frozen process checks require Linux procfs')
def test_frozen_replay_refuses_before_any_dispatch(tmp_path,bad):
    path,old_progress,old,delivery=fixture(tmp_path)
    if bad=='live':old['cases'][0]['generation_process']['pid']=os.getpid()
    if bad=='inventory':old['cases']=[]
    if bad=='not_terminal':old['phase']='running'
    if bad=='delivery':delivery.write_text('changed')
    write(old_progress,old)
    job=read(path);job['replay_from']['sha256']=digest(old_progress)
    if bad=='hash':job['replay_from']['sha256']='0'*64
    write(path,job)
    with pytest.raises(ValueError):run_parallel(path,runner=lambda *a:pytest.fail('no dispatch'))


def test_unsupported_frozen_replay_preserves_prior_run_and_dispatches_nothing(tmp_path, monkeypatch):
    from report_agent.evaluation import parallel_catalog
    path, old_progress, old, delivery = fixture(tmp_path)
    original = digest(old_progress)
    monkeypatch.setattr(parallel_catalog.sys, 'platform', 'win32')
    with pytest.raises(ValueError, match='requires Linux procfs'):
        run_parallel(path, runner=lambda *a: pytest.fail('Unsupported replay must not dispatch'))
    assert digest(old_progress) == original
