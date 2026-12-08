"""Missing candidate scope measures absent fields without inventing a relation."""
import json
from pathlib import Path
from unittest.mock import patch
import pytest
from report_agent.evaluation.result_job import run_job,digest


@pytest.mark.parametrize('rows',[[],[[1]]])
def test_verified_absent_dataset_is_zero_field_interface_after_fresh_bracket(tmp_path,rows):
    ref=tmp_path/'reference.cpt';ref.write_text('<WorkBook><TableDataMap><TableData name="main"><Query>SELECT 1 AS n</Query></TableData><TableData name="lookup"><Query>SELECT 1 AS n</Query></TableData></TableDataMap></WorkBook>')
    candidate=tmp_path/'candidate.cpt';candidate.write_text('<WorkBook><TableDataMap><TableData name="main"><Query>SELECT 1 AS n</Query></TableData></TableDataMap></WorkBook>')
    context={'target_id':'test','data_version':'test','parameters':{}}
    view={'id':'lookup','reference_scope':'reference_only','reference_dataset':'lookup','candidate_dataset':None,'candidate_absence_reason':'Frozen entire candidate inventory lacks authored reference lookup'}
    job={'case_id':'test','reference_cpt':str(ref),'reference_sha256':digest(ref),'candidate_cpt':str(candidate),
        'candidate_sha256':digest(candidate),'context':context,'views':[view],'max_rows':10,'executor_command':['fake']}
    path=tmp_path/'job.json';path.write_text(json.dumps(job));roles=[]
    def broker(command,**kwargs):
        request=json.loads(Path(command[-3]).read_text());roles.append(request['artifact_role'])
        assert request['artifact_role']!='candidate'
        receipt={'cpt_sha256':request['cpt_sha256'],'context':context,'artifact_role':request['artifact_role'],
            'complete':True,'truncated':False,'views':{'lookup':{'columns':[{'name':'n','type':'integer'}],'rows':rows}}}
        Path(command[-1]).write_text(json.dumps(receipt))
    with patch('report_agent.evaluation.result_job.subprocess.run',side_effect=broker):
        result=run_job(path,tmp_path/'out',execute=True)
    assert roles==['reference','reference_after']
    assert result['field_accuracy']==0 and result['field_score']['expected_fields']==1
    absent=json.loads((tmp_path/'out/candidate-receipt.json').read_text())
    assert absent['views']=={} and absent['query_executed'] is False
    assert result['field_metrics']['views'][0]['fields'][0]['state']=='missing'
    if not rows:assert result['field_metrics']['value_overlap_accuracy'] is None
