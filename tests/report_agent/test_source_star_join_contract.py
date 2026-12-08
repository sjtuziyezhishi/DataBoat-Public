import pytest
from report_agent.orchestration.codex_factory import _output_columns, _validate_output_contract


def test_nested_unqualified_star_includes_joined_derived_fields():
    source="SELECT c.*, oa.note FROM (SELECT * FROM (SELECT id,amount FROM old_ar) a LEFT JOIN (SELECT code,area FROM old_customer) b ON a.id=b.code) c LEFT JOIN (SELECT note FROM old_oa) oa ON 1=1"
    assert _output_columns(source)==('id','amount','code','area','note')
    with pytest.raises(ValueError,match='missing source output columns'):
        _validate_output_contract(source,'SELECT id,amount,note FROM new_ar')


def test_qualified_star_does_not_include_other_join_outputs():
    source='SELECT a.* FROM (SELECT id,amount FROM old_ar) a LEFT JOIN (SELECT code,area FROM old_customer) b ON a.id=b.code'
    assert _output_columns(source)==('id','amount')


def test_unqualified_star_with_unknown_physical_join_is_not_partially_resolved():
    with pytest.raises(ValueError,match='star'):
        _output_columns('SELECT * FROM (SELECT id FROM old_ar) a LEFT JOIN unknown_physical b ON a.id=b.id')


def test_independently_measured_projection_can_resolve_physical_star():
    _validate_output_contract('SELECT * FROM old_ar','SELECT id,amount FROM new_ar',source_columns=('id','amount'))
    with pytest.raises(ValueError,match='missing source output columns'):
        _validate_output_contract('SELECT * FROM old_ar','SELECT id FROM new_ar',source_columns=('id','amount'))


def test_star_resolves_cte_projection_with_explicit_column_aliases():
    assert _output_columns('WITH a AS (SELECT id,amount FROM old_ar) SELECT a.* FROM a')==('id','amount')


def test_filter_template_does_not_hide_joined_output_columns():
    source="SELECT * FROM (SELECT id,amount FROM old_ar WHERE 1=1 ${if(len(kind)==0,'',\" and kind='X'\")}) a LEFT JOIN (SELECT code,area FROM old_customer) b ON a.id=b.code"
    assert _output_columns(source)==('id','amount','code','area')


def test_finereport_connection_token_inside_scalar_lookup_is_not_a_schema_proof():
    source='SELECT x.* FROM (SELECT id,(SELECT TOP 1 c.name FROM [Legacy]A.dbo.Customer c) AS name FROM old_ar) x'
    assert _output_columns(source)==('id','name')
    assert '[Legacy]A.dbo.Customer' in source
