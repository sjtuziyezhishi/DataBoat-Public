"""New evaluator releases replay explicitly pinned terminal generation phases."""
import os
import sys
from pathlib import Path
import pytest
from report_agent.evaluation import parallel_catalog as p
from report_agent.evaluation.result_job import read,write,digest

pytestmark=pytest.mark.skipif(not sys.platform.startswith('linux'),
    reason='Actual historical replay verifies process absence using Linux procfs')


def fixture(tmp_path):
    source=tmp_path/'source.cpt';source.write_text('<WorkBook/>')
    transport=tmp_path/'transport.json';write(transport,{})
    evaluator=tmp_path/'evaluation.json';write(evaluator,{})
    script=tmp_path/'old/scripts/run_catalog_benchmark.py';script.parent.mkdir(parents=True);script.write_text('# formal synthetic runner')
    old_controller=tmp_path/'old/report_agent/evaluation/parallel_catalog.py';old_controller.parent.mkdir(parents=True);old_controller.write_text('# exact historical synthetic controller')
    case={'case_id':'one','name':'synthetic','source_cpt':str(source),'source_sha256':digest(source),'evaluation_job':str(evaluator)}
    old_job={'output':str(tmp_path/'old-run'),'transport_config':str(transport),'runtime':{},'max_workers':3,'case_runner':{'script':str(script),'sha256':digest(script)},'cases':[case]}
    path=tmp_path/'old-job.json';write(path,old_job)
    def generate(command,log,timeout):
        job=read(command[command.index('--job')+1]);out=Path(job['output']);out.mkdir();delivery=out/'delivery.cpt';delivery.write_text('<WorkBook/>')
        write(out/'progress.json',{'generation_complete':True,'cases':[{'case_id':'one','delivered_file':str(delivery),'delivered_sha256':digest(delivery)}]})
        return {'state':'complete','alive':False,'cleanup_verified':True,'pid':999999997,'command_pid':999999996}
    p.run_parallel(path,phase='generate',runner=generate)
    progress=tmp_path/'old-run/progress.json';checkpoint=tmp_path/'old-run/generation-checkpoint.json'
    for file in (progress,checkpoint):
        value=read(file);value['controller_sha256']=digest(old_controller);write(file,value)
    replay={'progress_file':str(progress),'sha256':digest(progress),'generation_checkpoint':{'file':str(checkpoint),'sha256':digest(checkpoint),'controller_file':str(old_controller)}}
    new=tmp_path/'new-job.json';write(new,{**old_job,'output':str(tmp_path/'new-run'),'replay_from':replay})
    return new,path,progress,checkpoint,old_controller


def test_historical_controller_generation_checkpoint_replays_only_evaluation(tmp_path):
    new,old,progress,checkpoint,controller=fixture(tmp_path);pins={str(x):digest(x) for x in (old,progress,checkpoint,controller)};calls=[]
    def evaluate(command,log,timeout):
        calls.append(command[-1]);assert command[-1]=='evaluate';return {'state':'complete','alive':False,'cleanup_verified':True}
    result=p.run_parallel(new,runner=evaluate)
    assert calls==['evaluate'] and result['cases'][0]['generation_process']['new_model_calls']==0
    assert all(digest(path)==sha for path,sha in pins.items())


@pytest.mark.parametrize('cleanup',[None,False,0,'true'])
def test_legacy_replay_also_requires_positive_tree_cleanup_receipt(tmp_path,cleanup):
    new,old,progress,checkpoint,controller=fixture(tmp_path)
    packet=read(progress);packet['phase']='complete'
    packet['cases'][0]['generation_process']['cleanup_verified']=cleanup
    write(progress,packet);job=read(new);job['replay_from'].pop('generation_checkpoint')
    job['replay_from']['sha256']=digest(progress);write(new,job)
    with pytest.raises(ValueError,match='barrier'):
        p.run_parallel(new,runner=lambda *args:pytest.fail('No dispatch without cleanup proof'))


@pytest.mark.parametrize('bad',['missing_checkpoint','extra_key','checkpoint_hash','wrong_controller','progress_controller','old_job','child_progress','delivery','live_pid','cleanup','checkpoint_inventory','runner','normalized_job','checkpoint_location','progress_process'])
def test_generation_checkpoint_replay_refuses_before_dispatch(tmp_path,bad):
    new,old,progress,checkpoint,controller=fixture(tmp_path);job=read(new);cp=read(checkpoint);pr=read(progress)
    if bad=='missing_checkpoint':job['replay_from'].pop('generation_checkpoint')
    if bad=='extra_key':job['replay_from']['generation_checkpoint']['trusted']=True
    if bad=='checkpoint_hash':job['replay_from']['generation_checkpoint']['sha256']='0'*64
    if bad=='wrong_controller':controller.write_text('# changed')
    if bad=='progress_controller':pr['controller_sha256']='0'*64
    if bad=='old_job':value=read(old);value['runtime']['table_budget']=19;write(old,value)
    if bad=='runner':Path(cp['case_runner']['script']).write_text('# changed runner')
    if bad=='normalized_job':cp['normalized_job_sha256']='0'*64
    if bad=='checkpoint_location':job['replay_from']['generation_checkpoint']['file']=str(tmp_path/'copied-checkpoint.json')
    if bad=='progress_process':pr['cases'][0]['generation_process']['command_pid']=999999995
    if bad=='child_progress':Path(cp['cases'][0]['generation_progress_file']).write_text('{}')
    if bad=='delivery':value=read(cp['cases'][0]['generation_progress_file']);Path(value['cases'][0]['delivered_file']).write_text('changed')
    if bad=='live_pid':cp['cases'][0]['generation_process']['pid']=os.getpid();pr['cases'][0]['generation_process']['pid']=os.getpid()
    if bad=='cleanup':cp['cases'][0]['generation_process']['cleanup_verified']=False;pr['cases'][0]['generation_process']['cleanup_verified']=False
    if bad=='checkpoint_inventory':cp['cases']=[]
    write(checkpoint,cp);write(progress,pr);job['replay_from']['sha256']=digest(progress)
    if bad=='checkpoint_location':write(tmp_path/'copied-checkpoint.json',cp)
    if bad!='checkpoint_hash' and 'generation_checkpoint' in job['replay_from']:job['replay_from']['generation_checkpoint']['sha256']=digest(checkpoint)
    write(new,job)
    with pytest.raises((ValueError,FileNotFoundError)):
        p.run_parallel(new,runner=lambda *args:pytest.fail('No evaluation or generation dispatch'))
