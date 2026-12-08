import hashlib
from report_agent.migration.source_scope import source_scope_contract

def test_source_filters_and_entity_roles_are_not_implicit_or_target_guesses():
    sql="SELECT p.DocNo FROM po_pomain p WHERE p.DocDate>='2022-01-01' AND (p.State IN (0,1) OR p.State IS NULL)"
    result=source_scope_contract(sql)
    assert result['source_sql_sha256']==hashlib.sha256(sql.encode()).hexdigest()
    assert result['status']=='static_outer_select'
    assert result['root_relations']==['po_pomain AS p']
    assert len(result['where_requirements'])==2
    assert '2022-01-01' in result['where_requirements'][0]
    assert result['target_mapping_verified'] is False

def test_procedural_source_is_not_described_as_a_verified_select_contract():
    assert source_scope_contract('EXEC unknown @x')['status']=='requires_source_investigation'
