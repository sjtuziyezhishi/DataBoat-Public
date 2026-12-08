"""Actual complete candidate interfaces prove missing fields without SQL calls."""
import pytest
from report_agent.evaluation import registered_broker as b


@pytest.mark.parametrize('present',[False,True])
def test_all_candidate_queries_required_for_field_absence(tmp_path,present):
    def workbook(path,query):
        path.write_text('<WorkBook><TableDataMap><TableData name="ds"><Connection><DatabaseName>test</DatabaseName></Connection><Query>'+query+'</Query></TableData></TableDataMap></WorkBook>')
    ref=tmp_path/'ref.cpt';candidate=tmp_path/'candidate.cpt'
    workbook(ref,'SELECT 1 AS required');workbook(candidate,'SELECT 1 AS '+('required' if present else 'other'))
    query='SELECT 1 AS required'
    import hashlib
    view={'id':'v','reference_scope':'missing_reference_fields','reference_dataset':'ds','candidate_dataset':None,
        'candidate_absence_reason':'Required exact output names absent across entire candidate inventory'}
    config={'view_contracts':[view],'reference_cpt_sha256':b.sha(ref),
        'resources':{'v':{'query_sha256':hashlib.sha256(query.encode()).hexdigest()}},
        'runtime':{'transport_config':{'database':'warehouse'},'registry_resources':[],
            'dataset_connections':{'candidate':{'test':'warehouse'},'reference':{'test':'warehouse'}}}}
    request={'artifact_role':'candidate','views':[view],'cpt':str(candidate),'reference_cpt':str(ref),
        'cpt_sha256':b.sha(candidate),'max_rows':10,'context':{'target_id':'test','data_version':'test','parameters':{}}}
    if present:
        with pytest.raises(ValueError,match='exists in candidate'):b.execute(request,config)
    else:
        receipt=b.execute(request,config)
        assert receipt['views']=={} and receipt['query_executed'] is False
        assert receipt['scope_absence_certification']['missing_reference_fields']==['required']
        assert receipt['scope_absence_certification']['all_candidate_query_contracts_verified'] is True
