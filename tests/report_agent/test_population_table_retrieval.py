"""Transactional candidates must survive common-dimension lexical noise."""
from types import SimpleNamespace
import pytest
from report_agent.evaluation.catalog_batch import _index
from report_agent.evidence.retriever import EnterpriseEvidenceRetriever
from report_agent.evidence.schema_scope import TABLE_PREFIX


def source():
    return SimpleNamespace(kind='sql',name='detail',parameters=('cPOID',),
        table_refs=('old_po_view',),source_sql='SELECT cPOID,cVenName,cexch_name,dnflat,iTaxPrice FROM old_po_view WHERE cPOID=${cPOID}',
        dataset_id='d',sql_sha256='synthetic',connection_name='old')


def fixture(line_name="demo_PM_PurchaseOrderLine"):
    names=['demo_PM_PurchaseOrder',line_name,'demo_PM_PurchaseOrder_Trl']
    names += ['CurrencySupplierRateMapping'+str(i) for i in range(30)]
    tables=[dict(TABLE_SCHEMA='dbo',TABLE_NAME=name) for name in names]
    columns={'dbo.'+name:[dict(COLUMN_NAME='ID',DATA_TYPE='bigint',ORDINAL_POSITION=1),
                         dict(COLUMN_NAME='Code',DATA_TYPE='nvarchar',ORDINAL_POSITION=2)] for name in names}
    return tables,columns


@pytest.mark.parametrize('with_columns',[False,True])
def test_business_population_survives_dimension_noise_at_both_selection_stages(with_columns):
    tables,columns=fixture();index=_index(tables,columns if with_columns else {})
    retriever=EnterpriseEvidenceRetriever(index,{},retrieval_budget=40,table_budget=4,max_schema_records=12)
    if with_columns:
        refs=retriever.retrieve_dataset('synthetic',source()).schema_refs
    else:refs=retriever.select_catalog_tables('synthetic',source())
    selected={r for r in refs if r.startswith(TABLE_PREFIX)}
    assert TABLE_PREFIX+'dbo.demo_PM_PurchaseOrder' in selected
    assert TABLE_PREFIX+'dbo.demo_PM_PurchaseOrderLine' in selected
    assert len(selected)==4
    if with_columns:
        assert len(refs)==12
        for ref in selected:
            name=ref[len(TABLE_PREFIX):]
            assert 'schema:u9:column:'+name+'.ID' in refs
            assert 'schema:u9:column:'+name+'.Code' in refs


def test_population_reservation_is_not_a_catalog_or_budget_expansion():
    tables,columns=fixture();index=_index(tables,columns)
    retriever=EnterpriseEvidenceRetriever(index,{},retrieval_budget=40,table_budget=1,max_schema_records=3)
    refs=retriever.retrieve_dataset('synthetic',source()).schema_refs
    assert len(refs)==3
    assert sum(r.startswith(TABLE_PREFIX) for r in refs)==1
    assert TABLE_PREFIX+'dbo.demo_PM_PurchaseOrder' in refs


def test_exact_source_named_candidate_is_not_displaced():
    tables,columns=fixture();tables.append(dict(TABLE_SCHEMA='dbo',TABLE_NAME='old_po_view'))
    index=_index(tables,{})
    retriever=EnterpriseEvidenceRetriever(index,{},retrieval_budget=40,table_budget=1)
    assert retriever.select_catalog_tables('synthetic',source())==(TABLE_PREFIX+'dbo.old_po_view',)


def test_abbreviated_order_line_is_a_discovery_candidate_not_a_mapping():
    tables,columns=fixture('demo_PM_POLine')
    retriever=EnterpriseEvidenceRetriever(_index(tables,{}),{},retrieval_budget=40,table_budget=2)
    selected=retriever.select_catalog_tables('synthetic',source())
    assert set(selected)=={TABLE_PREFIX+'dbo.demo_PM_PurchaseOrder',TABLE_PREFIX+'dbo.demo_PM_POLine'}
    narrow=EnterpriseEvidenceRetriever(_index(tables,{}),{},retrieval_budget=40,table_budget=1)
    assert narrow.select_catalog_tables('synthetic',source())==(TABLE_PREFIX+'dbo.demo_PM_PurchaseOrder',)


def test_processed_views_do_not_consume_both_base_population_slots():
    tables,columns=fixture('demo_PM_POLine')
    tables.extend([dict(TABLE_SCHEMA='dbo',TABLE_NAME='demo_PurchaseOrderReceiptView',TABLE_TYPE='VIEW'),
                   dict(TABLE_SCHEMA='dbo',TABLE_NAME='demo_PurchaseOrderShipmentView',TABLE_TYPE='VIEW')])
    r=EnterpriseEvidenceRetriever(_index(tables,{}),{},retrieval_budget=40,table_budget=2)
    assert set(r.select_catalog_tables('synthetic',source()))=={
        TABLE_PREFIX+'dbo.demo_PM_PurchaseOrder',TABLE_PREFIX+'dbo.demo_PM_POLine'}
