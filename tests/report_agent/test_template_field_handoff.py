import pytest


def test_shared_contract_distinguishes_full_source_interface_from_template_subset():
    from report_agent.agents.generation_contract import generation_contract
    fields=['Field'+str(i) for i in range(250)]
    value=generation_contract({'evidence':{'source_output_columns':fields,
        'source_template_field_bindings':{'fields':[{'column_name':'Field1'}]}}})
    assert value['required_source_output_aliases']==fields
    assert value['template_output_aliases']==['Field1']
    assert 'required_source_output_aliases' in __import__('report_agent.agents.generation_contract',fromlist=['CONTRACT_GUIDANCE']).CONTRACT_GUIDANCE
    assert generation_contract({})['required_source_output_aliases']==[]


def test_binding_aliases_are_requirements_and_not_physical_evidence():
    from report_agent.agents.generation_contract import generation_contract
    result = generation_contract({'evidence': {'source_template_field_bindings': {
        'fields': [{'column_name': 'Name'}, {'column_name': 'Code'}, {'column_name': 'Name'}],
        'complete': False, 'database_schema_verified': False}}})
    assert result['template_output_aliases'] == ['Name', 'Code']
    assert result['template_binding_scope'] == 'source CPT structured references; not a complete source SQL or verified U9 mapping'
    assert result['allowed_hypothesis_supporting_refs'] == []
    assert generation_contract({'source_template_field_bindings': {'fields': [{'column_name': 'ExpertAlias'}]}})['template_output_aliases'] == ['ExpertAlias']


def test_template_binding_does_not_bypass_unknown_full_source_star_contract():
    from report_agent.orchestration.codex_factory import _validate_output_contract
    with pytest.raises(ValueError, match='without source schema'):
        _validate_output_contract('SELECT i.* FROM dbo.old_items i', 'SELECT TOP 5 code FROM dbo.new_items')
