import inspect
from report_agent.evidence.retriever import EnterpriseEvidenceRetriever

def test_historical_live_budget_is_exposed():
    signature=inspect.signature(EnterpriseEvidenceRetriever)
    assert 'table_budget' in signature.parameters
    assert 'max_schema_records' in signature.parameters

def test_model_wire_groups_all_columns_with_original_identifiers():
    from report_agent.evidence.presentation import model_schema_records
    from report_agent.evidence.schema_scope import TABLE_PREFIX,COLUMN_PREFIX
    t=TABLE_PREFIX+'dbo.T';shared=dict(source_hash='h',metadata_source_hash='h',verification_origin='live-u9-catalog',verified_in_database=True)
    catalog={t:dict(shared,ref_id=t,name='dbo.T',display_name='T',terms=[],catalog_column_count=2)}
    for name in ['Code','Amount']:
        r=COLUMN_PREFIX+'dbo.T.'+name
        catalog[r]=dict(shared,ref_id=r,name=name,display_name=name+' decimal',terms=[name],parent_ref=t)
    groups=model_schema_records(catalog,tuple(catalog))
    assert len(groups)==1
    assert [c[0] for c in groups[0]['columns']]==['Code','Amount']
    assert groups[0]['column_ref_prefix']==COLUMN_PREFIX+'dbo.T.'
    assert groups[0]['catalog_column_count']==2

def test_oversize_prompt_fails_before_starting_codex():
    import pytest
    from report_agent.agents.codex_exec import CodexExecClient
    from report_agent.agents.base import DeterministicHardFailure
    with pytest.raises(DeterministicHardFailure, match='input.*limit'):
        CodexExecClient._build_prompt('role',{'text':'x'*1048576})

def test_cli_input_size_error_has_a_specific_safe_label():
    from report_agent.agents.codex_exec import sanitized_failure_diagnostic
    d=sanitized_failure_diagnostic('', 'Error: Input exceeds the maximum length of 1048576 characters. {"input_error_code":"input_too_large"}')
    assert d['category']=='input_limit'


def test_wire_preserves_column_description_and_terms():
    from report_agent.evidence.presentation import model_payload
    t='schema:u9:table:dbo.T';c='schema:u9:column:dbo.T.Amount'
    shared={'source_hash':'h','metadata_source_hash':'h','verification_origin':'live-u9-catalog','verified_in_database':True}
    rows=[dict(shared,ref_id=t,name='dbo.T',display_name='table',terms=['stock'],catalog_column_count=1),dict(shared,ref_id=c,name='Amount',display_name='Amount decimal nullable',terms=['money'],parent_ref=t)]
    original={'context':{'evidence':{'schema_records':rows}}}
    grouped=model_payload(original)['context']['evidence']['schema_records']
    assert grouped[0]['columns']==[['Amount','Amount decimal nullable',['money']]]
    assert original['context']['evidence']['schema_records']==rows

def test_live_schema_budget_selects_whole_tables_and_refuses_overflow():
    import pytest
    from types import SimpleNamespace
    from report_agent.evidence.index import EvidenceRecord,NormalizedEvidenceIndex
    records=[]
    for name in ['stock_a','stock_b','stock_c']:
        t='schema:u9:table:dbo.'+name
        records.append(EvidenceRecord(t,'u9',name,name,'',('stock',),(),'h'))
        for col in ['Code','Qty']:
            records.append(EvidenceRecord('schema:u9:column:dbo.'+name+'.'+col,'u9',col,col,t,('stock',),(),'h'))
    idx=NormalizedEvidenceIndex(1,tuple(records),{'u9':'h'},{'origin':'live-u9-catalog','live_schema_hash':'h'})
    dataset=SimpleNamespace(kind='sql',name='stock',parameters=(),table_refs=('stock',),source_sql='select stock',dataset_id='d',sql_sha256='h')
    retriever=EnterpriseEvidenceRetriever(idx,{},retrieval_budget=40,table_budget=2,max_schema_records=6)
    candidate=retriever.retrieve_dataset('r',dataset)
    assert len(candidate.schema_refs)==6
    assert sum(r.startswith('schema:u9:table:') for r in candidate.schema_refs)==2
    assert retriever.complete_schema_refs(candidate,(candidate.schema_refs[0],))
    with pytest.raises(ValueError,match='record limit'):
        EnterpriseEvidenceRetriever(idx,{},retrieval_budget=40,table_budget=2,max_schema_records=5).retrieve_dataset('r',dataset)


# A measured projection retains CPT casing, whereas the SQL parser normalizes
# identifiers. Comparing these two representations must use the same convention.
def test_measured_mixed_case_aliases_are_not_reported_as_missing():
    from report_agent.orchestration.codex_factory import _validate_output_contract
    _validate_output_contract('SELECT * FROM old',
        'SELECT TOP (10) a AS [iDate], b AS [cInvCode] FROM dbo.new',
        source_columns=('iDate','cInvCode'))
