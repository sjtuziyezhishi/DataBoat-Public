import pytest
from report_agent.evaluation.benchmark_validity import parameter_fingerprint, assess_benchmark_readiness


def test_unused_parameters_or_target_changes_do_not_create_new_source_bindings():
    a={'target_id':'one','data_version':'a','parameters':{'id':'x','unused':'a'}}
    b={'target_id':'two','data_version':'b','parameters':{'id':'x','unused':'b'}}
    assert parameter_fingerprint(a,parameter_names=['id'])==parameter_fingerprint(b,parameter_names=['id'])


def test_missing_source_binding_is_rejected():
    with pytest.raises(ValueError):parameter_fingerprint({'target_id':'one','parameters':{}},parameter_names=['id'])


@pytest.mark.parametrize('key,reason',[('scenario_bindings_complete','source_parameter_bindings_incomplete_or_extra'),
                                     ('case_context_consistent','inconsistent_target_identity')])
def test_technical_readiness_requires_correct_source_bindings_and_target(key,reason):
    c={'case_id':'x','family_id':'f','scope_complete':True,'baseline_preserved':True,key:False,
       'scenarios':[{'parameter_fingerprint':str(i),'positive_rows':1,'controls_passed':True,
                     'reference_stable':True} for i in [1,2]]}
    result=assess_benchmark_readiness([c])
    assert not result['technical_ready']
    assert reason in result['cases'][0]['blockers']
