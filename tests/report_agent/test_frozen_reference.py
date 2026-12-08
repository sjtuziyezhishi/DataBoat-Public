import copy
import unittest
import hashlib
import json

from report_agent.evaluation.result_job import check_frozen_reference
from report_agent.evaluation.result_job import run_job


def test_import_job_with_reference_drift_has_no_candidate_score(tmp_path):
    raw=b'<WorkBook><TableDataMap><TableData name="x"><Query>SELECT 1 AS a</Query></TableData></TableDataMap></WorkBook>'
    (tmp_path/'r.cpt').write_bytes(raw)
    ctx={'target_id':'fixture','data_version':'unchanged-label','parameters':{}}
    packet={'cpt_sha256':hashlib.sha256(raw).hexdigest(),'context':ctx,'complete':True,'truncated':False,
            'views':{'v':{'columns':[{'name':'a','type':'integer'}],'rows':[[1]]}}}
    (tmp_path/'frozen.json').write_text(json.dumps(packet))
    packet['views']['v']['rows']=[[2]]
    (tmp_path/'fresh.json').write_text(json.dumps(packet))
    job={'case_id':'fixture','reference_cpt':'r.cpt','candidate_cpt':'r.cpt',
         'reference_results':'fresh.json','candidate_results':'fresh.json','context':ctx,
         'views':[{'id':'v'}],'max_rows':10,'frozen_reference_results':'frozen.json',
         'frozen_reference_sha256':hashlib.sha256((tmp_path/'frozen.json').read_bytes()).hexdigest()}
    (tmp_path/'job.json').write_text(json.dumps(job))
    result=run_job(tmp_path/'job.json',tmp_path/'out')
    assert result['state']=='not_comparable'
    assert result['score'] is None and result['primary_score'] is None
    assert result['reason']=='reference_cohort_drift_or_unverified'


class FrozenReferenceTests(unittest.TestCase):
    def test_reference_drift_is_not_a_candidate_zero(self):
        context={'target_id':'fixture','data_version':'same-label','parameters':{}}
        frozen={'cpt_sha256':'r','context':context,'complete':True,'truncated':False,
                'views':{'v':{'columns':[{'name':'a','type':'integer'}],'rows':[[1]]}}}
        fresh=copy.deepcopy(frozen)
        kw={'reference_sha':'r','context':context,'views':[{'id':'v','ordered':False}],'max_rows':10}
        self.assertTrue(check_frozen_reference(frozen,{'reference':fresh},**kw)['passed'])
        fresh['views']['v']['rows']=[[2]]
        check=check_frozen_reference(frozen,{'reference':fresh,'reference_after':fresh},**kw)
        self.assertFalse(check['passed'])
        self.assertEqual(check['reason'],'reference_cohort_drift_or_unverified')

    def test_full_row_associations_are_checked(self):
        ctx={'target_id':'fixture','data_version':'frozen','parameters':{}}
        frozen={'cpt_sha256':'r','context':ctx,'complete':True,'truncated':False,
                'views':{'v':{'columns':[{'name':'id','type':'integer'},{'name':'a','type':'integer'}],
                              'rows':[[1,10],[2,20]]}}}
        fresh=copy.deepcopy(frozen);fresh['views']['v']['rows']=[[1,20],[2,10]]
        self.assertFalse(check_frozen_reference(frozen,{'reference':fresh},reference_sha='r',
              context=ctx,views=[{'id':'v','ordered':False}],max_rows=10)['passed'])
