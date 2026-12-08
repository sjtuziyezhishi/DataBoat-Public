"""Applicability excludes only independently re-certified zero-reference scope."""
from pathlib import Path
import copy,json
import pytest
from report_agent.evaluation.view_scope import candidate_only_scope,scope_field_metrics
from report_agent.evaluation.result_job import digest,write
from report_agent.evaluation.comparison_metadata import recertify_candidate_only,aggregate_comparison_metadata,write_metadata_overlay


def fixture(tmp_path):
    candidate=tmp_path/'candidate.cpt';reference=tmp_path/'reference.cpt'
    candidate.write_text('<WorkBook><TableDataMap><TableData name="main"/><TableData name="extra"/></TableDataMap></WorkBook>');reference.write_text('<WorkBook><TableDataMap><TableData name="main"/></TableDataMap></WorkBook>')
    spec={'id':'extra','reference_scope':'candidate_only','reference_dataset':None,'candidate_dataset':'extra','reference_absence_reason':'Explicit original inventory scope'}
    job={'case_id':'synthetic','candidate_cpt':str(candidate),'candidate_sha256':digest(candidate),'reference_cpt':str(reference),'reference_sha256':digest(reference),'context':{},'views':[{'id':'main'},spec]}
    cert=candidate_only_scope(spec,reference_cpt=reference,reference_sha256=job['reference_sha256'],candidate_cpt=candidate,candidate_sha256=job['candidate_sha256'])
    extra={'view_id':'extra','state':'not_applicable','score':None,'field_accuracy':None,'reference_scope':'candidate_only','scope_discrepancy':cert,'field_metrics':scope_field_metrics(cert),'candidate_sha256':job['candidate_sha256'],'reference_sha256':job['reference_sha256'],'context':{}}
    measured={'view_id':'main','state':'failed','score':0,'field_accuracy':0,'field_metrics':{'expected_fields':2}}
    return job,candidate,reference,[measured,extra]


@pytest.mark.parametrize('score,state',[(0,'failed'),(100,'passed'),(None,'not_comparable')])
def test_verified_extra_scope_does_not_erase_actual_reference_measurement(tmp_path,score,state):
    job,candidate,reference,records=fixture(tmp_path);records[0]['score']=score;records[0]['field_accuracy']=score
    before=copy.deepcopy(records);cert=recertify_candidate_only(job,candidate,reference,records);value=aggregate_comparison_metadata(job,candidate,reference,records)
    assert value['state']==state and value['score']==score and value['candidate_only_view_ids']==['extra']
    assert value['view_evaluation_coverage']==(0 if score is None else 1)
    assert value['unavailable_view_ids']==(['main'] if score is None else []) and records==before


def test_only_extras_do_not_create_perfect_score(tmp_path):
    job,candidate,reference,records=fixture(tmp_path);job['views']=job['views'][1:];records=records[1:]
    value=aggregate_comparison_metadata(job,candidate,reference,records)
    assert value['state']=='not_applicable' and value['score'] is None and value['view_evaluation_coverage'] is None


@pytest.mark.parametrize('bad',['state','certificate','fields','expected','context','sha','score'])
def test_uncertified_or_nonzero_scope_is_still_unavailable(tmp_path,bad):
    job,candidate,reference,records=fixture(tmp_path);extra=records[1]
    if bad=='state':extra['state']='execution_failed'
    if bad=='certificate':extra['scope_discrepancy']['candidate_dataset']='forged'
    if bad=='fields':extra['field_metrics']['views'][0]['fields']=[{'name':'hidden'}]
    if bad=='expected':extra['field_metrics']['expected_fields']=1
    if bad=='context':extra['context']={'forged':True}
    if bad=='sha':extra['candidate_sha256']='0'*64
    if bad=='score':extra['score']=100
    certs=recertify_candidate_only(job,candidate,reference,records)
    assert certs=={} and aggregate_comparison_metadata(job,candidate,reference,records)['candidate_only_view_ids']==[]


def overlay_fixture(tmp_path):
    job,candidate,reference,records=fixture(tmp_path);evaluation=tmp_path/'evaluation.json';write(evaluation,job)
    result={'case_id':job['case_id'],'job_sha256':digest(evaluation),'candidate_sha256':job['candidate_sha256'],'reference_sha256':job['reference_sha256'],'context':{},'view_results':records,'state':'not_comparable','score':None,'view_evaluation_coverage':.5,'field_metrics':{'expected_fields':2,'correct_fields':0},'field_score':{'accuracy':0},'field_accuracy':0,'primary_metric':'field_accuracy','primary_score':0}
    resultfile=tmp_path/'result.json';write(resultfile,result);config=tmp_path/'overlay-job.json';write(config,{'schema_version':1,'result_file':str(resultfile),'result_sha256':digest(resultfile),'evaluation_job_file':str(evaluation),'evaluation_job_sha256':digest(evaluation)})
    return config,resultfile,evaluation,candidate


def test_pure_file_overlay_preserves_all_field_scores_and_input_artifacts(tmp_path):
    config,resultfile,evaluation,candidate=overlay_fixture(tmp_path);before={p:digest(p) for p in [config,resultfile,evaluation,candidate]};output=tmp_path/'overlay.json';value=write_metadata_overlay(config,output)
    assert value['recomputed_metadata']['state']=='failed' and value['recomputed_metadata']['score']==0
    assert value['unchanged_reference_field_measurements']=={key:json.loads(resultfile.read_text()).get(key) for key in ['field_metrics','field_score','field_accuracy','primary_metric','primary_score']}
    assert value['query_executed'] is False and value['comparison_authorization_issued'] is False and value['new_score_measurement'] is False
    assert all(digest(p)==sha for p,sha in before.items())
    with pytest.raises(FileExistsError):write_metadata_overlay(config,output)


@pytest.mark.parametrize('bad',['result','job','candidate','extra_config','view_inventory','job_binding'])
def test_overlay_refuses_changed_pins_or_contract(tmp_path,bad):
    config,resultfile,evaluation,candidate=overlay_fixture(tmp_path)
    if bad in ['result','job','candidate']:{'result':resultfile,'job':evaluation,'candidate':candidate}[bad].write_text('{}')
    if bad=='extra_config':value=json.loads(config.read_text());value['trust_me']=True;write(config,value)
    if bad in ['view_inventory','job_binding']:
        value=json.loads(resultfile.read_text())
        if bad=='view_inventory':value['view_results'].pop()
        else:value['job_sha256']='0'*64
        write(resultfile,value);cfg=json.loads(config.read_text());cfg['result_sha256']=digest(resultfile);write(config,cfg)
    with pytest.raises(ValueError):write_metadata_overlay(config,tmp_path/'overlay.json')
    assert not (tmp_path/'overlay.json').exists()


def test_runtime_aggregation_preserves_fields_but_excludes_certified_extras(tmp_path,monkeypatch):
    from report_agent.evaluation import result_job
    job,candidate,reference,records=fixture(tmp_path)
    records[0]['field_metrics'].update(expected_field_denominator_complete=True,
        known_expected_fields=2,evaluated_fields=2,correct_fields=0,field_accuracy=0,views=[])
    for record in records:record['executor_called']=False
    def child(path,output,execute):
        spec=json.loads(Path(path).read_text())['views'][0]
        return copy.deepcopy(next(x for x in records if x['view_id']==spec['id']))
    monkeypatch.setattr(result_job,'run_job',child)
    output=tmp_path/'aggregate';output.mkdir()
    actual=result_job._execute_views_independently(job,candidate,reference,output)
    assert actual['state']=='failed' and actual['score']==0 and actual['view_evaluation_coverage']==1
    assert actual['field_accuracy']==0 and actual['field_metrics']['expected_fields']==2
    assert actual['field_metrics']['correct_fields']==0 and actual['field_metrics']['evaluated_fields']==2
    assert actual['field_metrics']['unavailable_view_ids']==[]


def test_overlay_refuses_coherently_pinned_forged_extra_certificate(tmp_path):
    config,resultfile,evaluation,candidate=overlay_fixture(tmp_path)
    result=json.loads(resultfile.read_text());result['view_results'][1]['scope_discrepancy']['candidate_dataset']='forged'
    write(resultfile,result);job=json.loads(config.read_text());job['result_sha256']=digest(resultfile);write(config,job)
    with pytest.raises(ValueError,match='recertified'):
        write_metadata_overlay(config,tmp_path/'overlay.json')
    assert not (tmp_path/'overlay.json').exists()


def test_overlay_supports_ordinary_single_view_result_without_child_array(tmp_path):
    config,resultfile,evaluation,candidate=overlay_fixture(tmp_path)
    job=json.loads(evaluation.read_text());job['views']=job['views'][:1];write(evaluation,job)
    result=json.loads(resultfile.read_text());result.pop('view_results');result.update(job_sha256=digest(evaluation),state='failed',score=0)
    write(resultfile,result);cfg=json.loads(config.read_text());cfg.update(result_sha256=digest(resultfile),evaluation_job_sha256=digest(evaluation));write(config,cfg)
    overlay=write_metadata_overlay(config,tmp_path/'overlay.json')
    assert overlay['recomputed_metadata']['state']=='failed' and overlay['recomputed_metadata']['view_evaluation_coverage']==1
    assert overlay['unchanged_reference_field_measurements']['field_score']==result['field_score']
