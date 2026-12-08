import copy
from report_agent.evaluation.result_equivalence import compare_receipts


def compare(rows, *, scoped=True):
    ctx={'target_id':'fixture','data_version':'frozen','parameters':{}}
    ref={'cpt_sha256':'r','context':ctx,'complete':True,'truncated':False,
         'views':{'v':{'columns':[{'name':'id','type':'integer'},{'name':'amount','type':'integer'}],
                       'rows':[[1,10],[2,20]]}}}
    cand=copy.deepcopy(ref);cand['cpt_sha256']='c'
    cand['views']['v']['columns'].append({'name':'unused','type':'text'})
    cand['views']['v']['rows']=rows
    return compare_receipts(ref,cand,reference_sha='r',candidate_sha='c',context=ctx,
        views=[{'id':'v','allow_extra_candidate_columns':scoped}])


def test_explicit_required_scope_ignores_only_extra_columns():
    assert compare([[1,10,'a'],[2,20,'b']])['score']==100
    assert compare([[1,10,'a'],[2,20,'b']],scoped=False)['score']==0


def test_required_scope_preserves_row_association_and_multiplicity():
    assert compare([[1,20,'a'],[2,10,'b']])['score']==0
    assert compare([[1,10,'a'],[2,20,'b'],[2,20,'c']])['score']==0
