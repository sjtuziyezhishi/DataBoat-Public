import pytest
from report_agent.evidence.index import EvidenceRecord, NormalizedEvidenceIndex
from report_agent.requirements.candidates import prepare_candidates
from tests.report_agent.test_requirements_contracts import valid_requirement


def index():
    records=[]
    for table in ['Orders', 'OrderLines']:
        ref='schema:u9:table:dbo.'+table
        records.append(EvidenceRecord(ref,'u9',table,'Order amount','',('amount','order'),(),'h'))
        for col in ['Amount', 'Other']:
            records.append(EvidenceRecord('schema:u9:column:dbo.'+table+'.'+col,'u9',col,col,ref,(),(),'h'))
    return NormalizedEvidenceIndex(1,tuple(records),{'u9':'h'}, {})


def test_alternatives_are_pending_and_full_table_closed():
    result=prepare_candidates(valid_requirement(),index(),{})
    assert len(result['fields'][0]['alternatives']) == 2
    assert result['fields'][0]['status']=='pending'
    assert len(result['schema_records']) == 6
    assert result['joins']==[]
    assert result['sha256']
    assert result['questions']


def test_frozen_discovery_table_scope_is_not_dropped_by_second_name_ranking():
    source=index();source=NormalizedEvidenceIndex(1,source.records,source.source_hashes,{'selected_catalog_tables':['dbo.OrderLines']})
    req=valid_requirement();req['fields']=[{'id':'f','label':'完全不同的业务文字','meaning':'完全不同的业务文字'}]
    result=prepare_candidates(req,source,{})
    assert set(result['schema_records'])=={'schema:u9:table:dbo.OrderLines','schema:u9:column:dbo.OrderLines.Amount','schema:u9:column:dbo.OrderLines.Other'}
    assert result['evidence']['origin']=='frozen_discovery_table_scope'


def test_explicit_record_budget_gap():
    result=prepare_candidates(valid_requirement(),index(),{},max_schema_records=2)
    assert result['missing'][0]['code']=='schema_budget_exceeded'
    assert not result['schema_records']


@pytest.mark.parametrize('budget',[0,21,True])
def test_table_budget_is_bounded(budget):
    with pytest.raises(ValueError): prepare_candidates(valid_requirement(),index(),{},table_budget=budget)

def test_source_hash_drift_rejected():
    source=index()
    changed=NormalizedEvidenceIndex(1,source.records,{'u9':'different'},source.config)
    with pytest.raises(ValueError,match='source identity'):
        prepare_candidates(valid_requirement(),changed,{})


def test_no_match_is_an_explicit_gap():
    requirement=valid_requirement()
    requirement['grain']='unrelated'
    requirement['fields']=[{'id':'unrelated','label':'unrelated','meaning':'unrelated'}]
    result=prepare_candidates(requirement,index(),{})
    assert result['missing'][0]['code']=='no_matching_evidence'
    assert result['fields'][0]['alternatives']==[]


def test_knowledge_assertions_cannot_bypass_scope_checks():
    with pytest.raises(ValueError,match='scoped confirmation'):
        prepare_candidates(valid_requirement(),index(),{},knowledge=[{'status':'confirmed'}])


def test_budget_checks_model_view_not_private_archive(monkeypatch):
    import report_agent.requirements.candidates as module
    original=module.model_record_catalog
    def verbose(*args):
        rows=original(*args)
        for row in rows.values():row['internal_audit_notes']='x'*1100000
        return rows
    monkeypatch.setattr(module,'model_record_catalog',verbose)
    result=prepare_candidates(valid_requirement(),index(),{})
    assert len(result['schema_records'])==6
