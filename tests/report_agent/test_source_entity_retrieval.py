from types import SimpleNamespace
from report_agent.evidence.clues import semantic_terms
from report_agent.evidence.index import EvidenceRecord,NormalizedEvidenceIndex
from report_agent.evidence.retriever import EnterpriseEvidenceRetriever


def test_short_financial_alias_does_not_cross_sql_token_boundaries():
    assert 'currency' not in semantic_terms('a.cVenCode = b.cVenCode')
    assert 'currency' in semantic_terms('ActualBCAmount')
    assert 'aging' not in semantic_terms('management_report')


def test_purchase_order_source_ranks_order_and_supplier_above_unrelated_receipts():
    tables=['demo_Base_Currency','demo_RPT_SubcontractMaterialRcv','demo_input_report',
            'demo_PM_PurchaseOrder','demo_CBO_Supplier']
    records=[]
    for table in tables:
        ref='schema:u9:table:dbo.'+table
        records.append(EvidenceRecord(ref,'u9',table,table,'',(table,),(),'frozen'))
        records.append(EvidenceRecord('schema:u9:column:dbo.'+table+'.ID','u9','ID','ID bigint',ref,('ID',),(),'frozen'))
    index=NormalizedEvidenceIndex(1,tuple(records),{'u9':'frozen'},{'origin':'live-u9-catalog','live_schema_hash':'frozen'})
    dataset=SimpleNamespace(kind='sql',name='ds1',parameters=(),table_refs=('po_pomain','Vendor'),
                            source_sql='select a.cPOID,a.cVenCode,b.cVenName from po_pomain a left join Vendor b on a.cVenCode=b.cVenCode',
                            dataset_id='dataset-001',sql_sha256='source')
    found=EnterpriseEvidenceRetriever(index,{},retrieval_budget=40,table_budget=2).retrieve_dataset('fixture',dataset)
    selected=[r for r in found.schema_refs if ':table:' in r]
    assert 'schema:u9:table:dbo.demo_PM_PurchaseOrder' in selected
    assert 'schema:u9:table:dbo.demo_CBO_Supplier' in selected
