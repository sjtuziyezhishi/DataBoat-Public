"""Diagnostic exports retain true duplicate counts from complete page receipts."""
import json
from report_agent.evaluation.catalog_batch import export_differences
from report_agent.evaluation.complete_relation import POLICY


def test_exact_paged_duplicate_counts_reach_field_differences(tmp_path):
    proof={'policy':POLICY,'complete':True,'exact_row_count':3,'distinct_encoded_rows':1,
        'pages':1,'page_rows':2,'max_pages':2,'exhaustion_observed':True,
        'independent_count_verified':True,'row_association_preserved':True,'hash_equality_used':False}
    reference={'complete':True,'truncated':False,'views':{'v':{'columns':[{'name':'n','type':'integer'}],
        'rows':[[1]],'row_multiplicities':[3],'complete_relation':proof}}}
    candidate={'complete':True,'truncated':False,'views':{'v':{'columns':[{'name':'n','type':'integer'}],'rows':[[1]]}}}
    for role,packet in [('reference',reference),('candidate',candidate)]:
        (tmp_path/(role+'-receipt.json')).write_text(json.dumps(packet))
    export_differences(tmp_path)
    difference=json.loads((tmp_path/'field-differences.json').read_text())[0]
    assert difference['reference_count']==3 and difference['candidate_count']==1
    assert difference['missing']==[{'typed_value':['integer','1'],'count':2}]
