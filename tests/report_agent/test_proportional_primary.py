import json

from report_agent.evaluation.catalog_report import summarize_catalog
from report_agent.evaluation.result_job import attach_primary_field_score


def measurement(matches=1, count=2):
    return attach_primary_field_score({'score':0,'field_accuracy':0,'field_metrics':{
        'expected_fields':1,'evaluated_fields':1,'correct_fields':0,
        'expected_field_denominator_complete':True,'evaluation_coverage':1,
        'views':[{'id':'v','comparison_scope':'column_multiset_only',
                  'fields':[{'name':'amount','state':'incorrect','matched_cells':matches,'expected_cells':count}]}]}})


def test_catalog_uses_macro_partial_score_retaining_strict_score():
    result=summarize_catalog({'cases':[{'case_id':'small','evaluation':measurement(1,2)},
                                     {'case_id':'large','evaluation':measurement(90,100)}]})
    assert result['primary_metric']=='value_overlap_accuracy'
    assert result['mean_primary_score']==70
    assert result['field_accuracy']==0
    assert result['cases'][0]['primary_score']==50


def test_catalog_missing_values_never_fall_back_to_strict_zero():
    result=summarize_catalog({'cases':[{'case_id':'known','evaluation':measurement()},
                                     {'case_id':'unknown','evaluation':{'state':'execution_failed'}}]})
    assert result['mean_primary_score'] is None
    assert result['primary_scored_cases']==1


def test_primary_duplicate_candidate_key_gets_partial_not_free_credit():
    from report_agent.evaluation.field_accuracy import compare_fields
    context={'target_id':'test','data_version':'v','parameters':{}}
    reference={'cpt_sha256':'r','context':context,'complete':True,'truncated':False,'views':{'v':{
        'columns':[{'name':'id','type':'text'},{'name':'amount','type':'integer'}],
        'rows':[['a',1],['b',2]]}}}
    candidate=json.loads(json.dumps(reference));candidate['cpt_sha256']='c'
    candidate['views']['v']['rows']=[['a',1],['a',1],['b',2]]
    fields=compare_fields(reference,candidate,reference_sha='r',candidate_sha='c',context=context,views=[{'id':'v','keys':['id']}])
    result=attach_primary_field_score({'score':0,'field_accuracy':fields['field_accuracy'],'field_metrics':fields})
    assert round(result['primary_score'],3)==66.667
