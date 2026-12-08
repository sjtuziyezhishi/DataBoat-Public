from report_agent.reporting.business_scope import compare_template_field_bindings


def template(field, column=0):
    return f'''<WorkBook><Report name="sheet1"><CellElementList><C c="{column}" r="1">
        <O t="DSColumn"><Attributes dsName="ds1" columnName="{field}"/></O>
        </C></CellElementList></Report></WorkBook>'''.encode()


def test_same_template_slot_exposes_renamed_target_field_without_proving_semantics():
    result=compare_template_field_bindings(template('old_requirements'),template('header_memo'))
    assert result['correspondence_candidates'][0]['source_fields']==['old_requirements']
    assert result['correspondence_candidates'][0]['target_fields']==['header_memo']
    assert result['correspondence_candidates'][0]['field_names_changed']
    assert not result['business_equivalence_verified']


def test_same_field_name_in_another_cell_does_not_manufacture_same_slot_mapping():
    result=compare_template_field_bindings(template('value'),template('value',column=1))
    assert result['correspondence_candidates']==[]
    assert len(result['unmatched_source_bindings'])==1
    assert len(result['unmatched_target_bindings'])==1
