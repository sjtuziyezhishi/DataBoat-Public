import hashlib,json
from pathlib import Path
import pytest
from report_agent.evaluation.view_scope import candidate_only_scope
from report_agent.evaluation.result_job import run_job


def setup(tmp_path):
    def cpt(path,names):
        path.write_text('<WorkBook><TableDataMap>'+''.join('<TableData name="'+name+'"><Query>SELECT 1 AS value</Query></TableData>' for name in names)+'</TableDataMap></WorkBook>')
        return hashlib.sha256(path.read_bytes()).hexdigest()
    reference=tmp_path/'reference.cpt';candidate=tmp_path/'candidate.cpt'
    rs=cpt(reference,['ds']);cs=cpt(candidate,['ds','extra'])
    scope={'id':'extra','reference_dataset':None,'candidate_dataset':'extra','reference_scope':'candidate_only',
           'reference_absence_reason':'Frozen reference inventory has no dataset for this retained source scope.'}
    kwargs={'reference_cpt':reference,'reference_sha256':rs,'candidate_cpt':candidate,'candidate_sha256':cs}
    context={'target_id':'synthetic','data_version':'synthetic','parameters':{}}
    table={'columns':[{'name':'a','type':'integer'},{'name':'b','type':'integer'}],'rows':[[1,2]]}
    for role,sha in [('reference',rs),('candidate',cs)]:
        (tmp_path/(role+'.json')).write_text(json.dumps({'cpt_sha256':sha,'context':context,'complete':True,'truncated':False,'views':{'main':table}}))
    job={'case_id':'synthetic','reference_cpt':str(reference),'candidate_cpt':str(candidate),
         'reference_sha256':rs,'candidate_sha256':cs,'reference_results':str(tmp_path/'reference.json'),
         'candidate_results':str(tmp_path/'candidate.json'),'context':context,'max_rows':10,
         'views':[{'id':'main','reference_dataset':'ds','candidate_dataset':'ds','ordered':False},scope]}
    return scope,kwargs,job


def test_explicit_scope_certifies_zero_without_correctness(tmp_path):
    scope,kwargs,_=setup(tmp_path);result=candidate_only_scope(scope,**kwargs)
    assert result['expected_fields']==0 and result['denominator_verified']
    assert result['comparison_scope']=='candidate_only_not_scored'
    assert result['business_equivalence_verified'] is False and result['human_approved'] is False
    assert candidate_only_scope({k:v for k,v in scope.items() if k!='reference_scope'},**kwargs) is None


@pytest.mark.parametrize('change',[
 {'reference_dataset':'ds'},{'candidate_dataset':'ds'},{'candidate_dataset':'missing'},
 {'reference_absence_reason':''},{'reference_scope':'unknown'},
])
def test_invalid_scope_never_becomes_zero_denominator(tmp_path,change):
    scope,kwargs,_=setup(tmp_path)
    with pytest.raises(ValueError):candidate_only_scope({**scope,**change},**kwargs)


@pytest.mark.parametrize('kind',['fingerprint','duplicate','malformed'])
def test_reference_inventory_must_be_real_frozen_valid_and_unique(tmp_path,kind):
    scope,kwargs,_=setup(tmp_path);p=kwargs['reference_cpt']
    if kind=='fingerprint':kwargs['reference_sha256']='a'*64
    else:
        p.write_text('<WorkBook><TableDataMap><TableData name="ds"/><TableData name="ds"/></TableDataMap></WorkBook>' if kind=='duplicate' else '<broken>')
        kwargs['reference_sha256']=hashlib.sha256(p.read_bytes()).hexdigest()
    with pytest.raises(ValueError):candidate_only_scope(scope,**kwargs)


def test_all_reference_accuracy_survives_explicit_extra_scope(tmp_path):
    _,_,job=setup(tmp_path);path=tmp_path/'job.json';path.write_text(json.dumps(job))
    result=run_job(path,tmp_path/'result')
    fields=result['field_metrics']
    assert result['field_accuracy']==100 and fields['expected_fields']==2 and fields['evaluated_fields']==2
    assert fields['expected_field_denominator_complete'] and fields['evaluation_coverage']==1
    assert fields['candidate_only_view_ids']==['extra'] and fields['unknown_denominator_view_ids']==[]
    assert result['score']==100 and result['state']=='passed'
    assert result['view_evaluation_coverage']==1 and fields['unavailable_view_ids']==[]
    extra=result['view_results'][1]
    assert extra['state']=='not_applicable' and extra['score'] is None and extra['field_accuracy'] is None
    assert extra['scope_discrepancy']['candidate_dataset']=='extra' and not extra['executor_called']


def test_candidate_only_batch_has_no_numeric_accuracy(tmp_path):
    scope,_,job=setup(tmp_path);job['views']=[scope];path=tmp_path/'job.json';path.write_text(json.dumps(job))
    result=run_job(path,tmp_path/'result',execute=True)
    assert result['field_metrics']['expected_fields']==0 and result['field_accuracy'] is None
    assert result['score'] is None and not result['executor_called']


def test_null_mapping_without_explicit_contract_remains_unknown(tmp_path):
    scope,_,job=setup(tmp_path);scope.pop('reference_scope');job['views']=[scope]
    path=tmp_path/'job.json';path.write_text(json.dumps(job));result=run_job(path,tmp_path/'result')
    assert not result['field_metrics']['expected_field_denominator_complete']
    assert result['field_accuracy'] is None


def test_scope_requires_explicit_frozen_reference_sha(tmp_path):
    scope,_,job=setup(tmp_path);job['views']=[scope];job.pop('reference_sha256')
    path=tmp_path/'job.json';path.write_text(json.dumps(job));result=run_job(path,tmp_path/'result')
    assert result['state']=='execution_failed' and result['field_score']['expected_fields'] is None


def test_unknown_mapping_still_blocks_complete_reference_denominator(tmp_path):
    _,_,job=setup(tmp_path)
    job['views'].append({'id':'unresolved','reference_dataset':None,'candidate_dataset':'ds'})
    path=tmp_path/'job.json';path.write_text(json.dumps(job));result=run_job(path,tmp_path/'result')
    assert result['field_metrics']['known_expected_fields']==2
    assert result['field_metrics']['unknown_denominator_view_ids']==['unresolved']
    assert result['field_metrics']['expected_fields'] is None and result['field_accuracy'] is None
    assert result['field_metrics']['candidate_only_view_ids']==['extra']


def test_scope_certification_final_mutation_invalidates_zero_denominator(tmp_path,monkeypatch):
    from report_agent.evaluation import result_job
    scope,_,job=setup(tmp_path);job['views']=[scope]
    original=result_job.candidate_only_scope
    def mutate(*args,**kwargs):
        result=original(*args,**kwargs)
        candidate=Path(kwargs['candidate_cpt'])
        candidate.write_bytes(candidate.read_bytes()+b'<!--changed-->')
        return result
    monkeypatch.setattr(result_job,'candidate_only_scope',mutate)
    path=tmp_path/'job.json';path.write_text(json.dumps(job));result=run_job(path,tmp_path/'result')
    assert result['state']=='execution_failed' and result['field_score']['expected_fields'] is None
