from copy import deepcopy
import pytest
from report_agent.migration.decisions import scoped_migration_decisions


def packet():
    return {'version':1,'source_sha256':'source','decisions':[{
        'id':'temporary-date','dataset_ids':['dataset-001'],'status':'user_confirmed_temporary',
        'instruction':'Use the approved temporary date, retain NULL when absent.',
        'disclosure':'Not proven equivalent to original date.',
        'schema_refs':['schema:u9:column:dbo.Ship.Date'],
        'authorization':'User explicitly chose this substitution.'}]}


def test_scoped_decision_retains_disclosure_without_claiming_business_equivalence():
    result=scoped_migration_decisions(packet(),'source','dataset-001',{'dataset-001'},['schema:u9:column:dbo.Ship.Date'])
    assert result['decisions'][0]['disclosure']
    assert result['business_equivalence_verified'] is False
    assert scoped_migration_decisions(packet(),'source','dataset-002',{'dataset-001','dataset-002'},['schema:u9:column:dbo.Ship.Date'])['decisions']==[]


@pytest.mark.parametrize('mutation', ['fingerprint','identifier','dataset','status','disclosure'])
def test_invalid_decision_fails_before_model(mutation):
    p=deepcopy(packet()); refs=['schema:u9:column:dbo.Ship.Date']
    if mutation=='fingerprint':p['source_sha256']='other'
    if mutation=='identifier':refs=[]
    if mutation=='dataset':p['decisions'][0]['dataset_ids']=['unknown']
    if mutation=='status':p['decisions'][0]['status']='model_guess'
    if mutation=='disclosure':p['decisions'][0]['disclosure']=''
    with pytest.raises(ValueError):scoped_migration_decisions(p,'source','dataset-001',{'dataset-001'},refs)

def test_decision_reaches_generation_roles_without_becoming_requirement_schema():
    from report_agent.orchestration.codex_factory import CodexAgentContext
    decision=scoped_migration_decisions(packet(),'source','dataset-001',{'dataset-001'},['schema:u9:column:dbo.Ship.Date'])
    context=CodexAgentContext('report','migration','U9',private_source={'migration_decisions':decision})
    for role in ('planner','worker'):
        assert context.to_dict(role)['evidence']['migration_decisions']==decision
    for role in ('requirement','supervisor'):
        assert 'migration_decisions' not in context.to_dict(role)['evidence']


def pending_packet():
    p=packet();e=p['decisions'][0]
    e.update(kind='pending_output',schema_refs=[],missing_output_fields=['data_14'],
             instruction='Keep CAST(NULL AS VARCHAR(20)) AS data_14, pending OA source review.',
             disclosure='OA source is unavailable; data_14 is intentionally unknown, not migrated.')
    return p


def test_pending_output_does_not_require_fabricated_physical_evidence():
    p=pending_packet()
    result=scoped_migration_decisions(p,'source','dataset-001',{'dataset-001'},[])
    assert result['decisions'][0]['schema_refs']==[]
    assert result['decisions'][0]['missing_output_fields']==['data_14']
    assert result['business_equivalence_verified'] is False
    result['decisions'][0]['missing_output_fields'].append('other')
    assert p['decisions'][0]['missing_output_fields']==['data_14']


@pytest.mark.parametrize('fields',[[],[''],['data_14','data_14'],['data_14',None],'data_14'])
def test_pending_output_requires_explicit_unique_field_names(fields):
    p=pending_packet();p['decisions'][0]['missing_output_fields']=fields
    with pytest.raises(ValueError):
        scoped_migration_decisions(p,'source','dataset-001',{'dataset-001'},[])


def test_unknown_decision_kind_cannot_waive_physical_scope():
    p=pending_packet();p['decisions'][0]['kind']='anything'
    with pytest.raises(ValueError):
        scoped_migration_decisions(p,'source','dataset-001',{'dataset-001'},[])


def test_requirement_gets_exact_outer_outputs_and_pending_names_without_u9_evidence():
    from report_agent.orchestration.codex_factory import CodexAgentContext
    decision=scoped_migration_decisions(pending_packet(),'source','dataset-001',{'dataset-001'},[])
    context=CodexAgentContext('r','migration','U9',private_source={
        'source_sql':'SELECT a, CAST(NULL AS VARCHAR(20)) AS data_14 FROM (SELECT a, internal_only FROM old_source) q',
        'migration_decisions':decision})
    for role in ('requirement','planner','worker','reviewer','monolithic'):
        evidence=context.to_dict(role)['evidence']
        assert evidence['source_output_columns']==['a','data_14']
    evidence=context.to_dict('requirement')['evidence']
    assert evidence['pending_output_fields']==['data_14']
    assert 'migration_decisions' not in evidence
    assert 'schema_records' not in evidence
