import pytest

from report_agent.evidence.index import EvidenceRecord, NormalizedEvidenceIndex
from report_agent.evidence.schema_scope import model_record_catalog, live_schema_contract
from report_agent.orchestration.codex_factory import CodexAgentContext
from report_agent.orchestration.codex_factory import CodexVariantFactory
from report_agent.evidence.models import CandidateEvidenceSet, EvidencePack
from report_agent.domain.artifacts import QueryPlan, IdentifierHypothesis, SQLCandidate
from report_agent.evidence.retriever import EnterpriseEvidenceRetriever
from report_agent.evidence.models import EvidenceSelection
from report_agent.evidence.preparation import DataPreparationMode, EvidencePreparationService
from report_agent.agents.base import AgentResult
from report_agent.domain.artifacts import ModelUsage
from types import SimpleNamespace


def test_requirement_receives_original_sql_and_parameters_without_u9_catalog():
    context = CodexAgentContext('r1', 'migration', 'U9', private_source={
        'dataset_name': 'forecast', 'source_sql': 'SELECT years FROM old',
        'source_parameters': ['dates'], 'unrelated_private_value': 'hidden',
        'source_related_queries': {'queries': [{'source_sql': 'SELECT c.Code=r.customer FROM legacy r'}]},
    })
    view = context.to_dict('requirement')['evidence']
    assert view['source_sql'] == 'SELECT years FROM old'
    assert view['source_parameters'] == ['dates']
    assert view['source_related_queries']['queries'][0]['source_sql'].endswith('FROM legacy r')
    assert 'unrelated_private_value' not in view
    assert not context.to_dict('supervisor')['evidence']


def test_requirement_and_supervisor_do_not_receive_u9_probe_measurements():
    context=CodexAgentContext('r1','migration','U9',evidence={
        'runtime_observations':{'observations':[{'observation_id':'u9-probe','schema_refs':[]}]}})
    assert 'runtime_observations' not in context.to_dict('requirement')['evidence']
    assert 'runtime_observations' not in context.to_dict('supervisor')['evidence']
    assert 'runtime_observations' in context.to_dict('planner')['evidence']


def index():
    table = 'schema:u9:table:dbo.AR'
    column = 'schema:u9:column:dbo.AR.ID'
    records = (EvidenceRecord(table, 'u9', 'dbo.AR', 'AR', '', (), (), 'catalog-hash'),
               EvidenceRecord(column, 'u9', 'ID', 'ID (bigint)', table, (), (table,), 'catalog-hash'))
    return NormalizedEvidenceIndex(1, records, {'u9': 'catalog-hash'}, {
        'origin': 'live-u9-catalog', 'live_schema_hash': 'catalog-hash',
        'object_types': {table: 'view'},
    })


def test_model_catalog_retains_live_provenance_and_complete_column_counts():
    source = index()
    refs = tuple(row.ref_id for row in source.records)
    catalog = model_record_catalog(source, refs)
    contract = live_schema_contract(catalog, refs)
    assert contract['table_count'] == 1
    assert contract['column_count'] == 1
    assert catalog['schema:u9:table:dbo.AR']['object_type'] == 'view'


def test_live_catalog_cannot_silently_downgrade_bad_provenance():
    source = index()
    bad = NormalizedEvidenceIndex(1, source.records, {'u9': 'other-hash'}, source.config)
    with pytest.raises(ValueError, match='provenance'):
        model_record_catalog(bad, tuple(row.ref_id for row in source.records))


def closed_factory():
    source=index();refs=tuple(row.ref_id for row in source.records)
    pack=EvidencePack.for_planner_direct(CandidateEvidenceSet('r1','schema','corpus',refs,(),(),(),10))
    context=CodexAgentContext('r1','migration','U9',evidence_pack=pack,
        evidence={'record_catalog':model_record_catalog(source,refs)})
    return CodexVariantFactory(None,context),refs


def test_complete_live_catalog_rejects_hypothesized_nonexistent_column():
    factory,refs=closed_factory()
    hypothesis=IdentifierHypothesis('column','dbo.AR.real_income',(refs[-1],),'measure','low','old source name','query cannot execute')
    plan=QueryPlan('r1',('map source',),refs,(),(hypothesis,))
    with pytest.raises(ValueError,match='captured physical'):
        factory._validate_plan(plan)


def test_complete_live_catalog_keeps_semantic_hypothesis_on_existing_column():
    factory,refs=closed_factory()
    hypothesis=IdentifierHypothesis('column','dbo.AR.ID',(refs[-1],),'join_key','low','possible source-key correspondence','wrong association')
    factory._validate_plan(QueryPlan('r1',('map source',),refs,(),(hypothesis,)))


def test_sql_validation_cannot_use_hypotheses_to_add_a_live_column():
    factory,refs=closed_factory()
    hypothesis=IdentifierHypothesis('column','dbo.AR.real_income',(refs[-1],),'measure','low','old source name','query cannot execute')
    plan=QueryPlan('r1',('map source',),refs,(),(hypothesis,))
    with pytest.raises(ValueError):
        factory._validate_candidate(SQLCandidate('r1','SELECT TOP 5 r.real_income FROM dbo.AR r','tsql'),plan)


def live_retriever():
    source = index()
    table = 'schema:u9:table:dbo.AR'
    records = source.records + tuple(
        EvidenceRecord('schema:u9:column:dbo.AR.'+name, 'u9', name,
                       'receivable '+name, table, ('receivable',), (table,), 'catalog-hash')
        for name in ('amount', 'dueDate', 'currency'))
    source = NormalizedEvidenceIndex(1, records, source.source_hashes, source.config)
    return EnterpriseEvidenceRetriever(source, {}, retrieval_budget=2)


def candidates(retriever):
    return retriever.retrieve_dataset('r1', SimpleNamespace(
        dataset_id='dataset-007', name='receivable forecast', kind='sql',
        source_sql='SELECT amount FROM receivables', parameters=(),
        table_refs=('receivables',), sql_sha256='source-hash'))


def test_retrieval_budget_selects_tables_without_truncating_their_columns():
    retriever = live_retriever()
    result = candidates(retriever)
    assert set(result.schema_refs) == {row.ref_id for row in retriever.index.records}
    model_record_catalog(retriever.index, result.schema_refs)


def test_expert_table_selection_keeps_complete_live_columns():
    retriever = live_retriever()
    frozen = candidates(retriever)
    class Expert:
        def run(self, value):
            selection = EvidenceSelection('r1', frozen.snapshot_hash,
                ('schema:u9:table:dbo.AR',), (), (), (), ())
            return AgentResult(selection, ModelUsage('data_expert', 1, 1, 'test'))
    result = EvidencePreparationService(retriever, Expert()).prepare_candidates(
        DataPreparationMode.EXPERT, frozen, 'receivable forecast')
    assert set(result.pack.selected_schema_refs) == set(frozen.schema_refs)


def test_live_retrieval_ranks_field_coverage_over_a_generic_customer_table():
    table1='schema:u9:table:dbo.Customer'
    table2='schema:u9:table:dbo.ProcessedResult'
    records=[]
    for table,label,columns in ((table1,'客户 应收 金额 币种 汇率 日期',('CustomerCode','Name')),
                                (table2,'ProcessedResult',('AccrueCust_Code','UnreceivedAmount','Currency','ExchRate','DueDate'))):
        records.append(EvidenceRecord(table,'u9',table.split(':')[-1],label,'',(),(),'catalog-hash'))
        for name in columns:
            records.append(EvidenceRecord(table.replace(':table:',':column:')+'.'+name,
                'u9',name,name,table,(),(table,),'catalog-hash'))
    source=NormalizedEvidenceIndex(1,tuple(records),{'u9':'catalog-hash'},
        {'origin':'live-u9-catalog','live_schema_hash':'catalog-hash'})
    retriever=EnterpriseEvidenceRetriever(source,{},retrieval_budget=1)
    result=retriever.retrieve_dataset('r1',SimpleNamespace(
        dataset_id='dataset-007',name='收款预测',kind='sql',parameters=('dates',),
        source_sql='SELECT terminalCus,cexchName,SUM(outstandingAmount*dnflat),years,months,weeks FROM receivables GROUP BY terminalCus,cexchName,years,months,weeks',
        table_refs=('receivables',),sql_sha256='source-hash'))
    assert table2 in result.schema_refs


def test_processed_receivable_balance_is_not_replaced_by_receipt_unapplied_balance():
    ar='schema:u9:table:dbo.DebtView';cash='schema:u9:table:dbo.CashView'
    records=[]
    for table,columns in ((ar,('AccrueCust_Code','UnreceivedAmount','Currency','ExchRate','DueDate')),
                          (cash,('AccrueCust_Code','Currency','ExchRate','Received_OCMoney','TotalBalance_OCMoney','BusinessDate','ARBillDocID'))):
        records.append(EvidenceRecord(table,'u9',table.split(':')[-1],table,'',(),(),'catalog-hash'))
        for name in columns:
            records.append(EvidenceRecord(table.replace(':table:',':column:')+'.'+name,'u9',name,name,table,(),(table,),'catalog-hash'))
    source=NormalizedEvidenceIndex(1,tuple(records),{'u9':'catalog-hash'},
        {'origin':'live-u9-catalog','live_schema_hash':'catalog-hash','object_types':{ar:'view',cash:'view'}})
    retriever=EnterpriseEvidenceRetriever(source,{},retrieval_budget=1)
    result=retriever.retrieve_dataset('r1',SimpleNamespace(dataset_id='d1',name='收款预测',kind='sql',parameters=(),
        source_sql='SELECT terminalCus,cexchName,SUM(outstandingAmount*dnflat) FROM receivables LEFT JOIN income ON receivables.ID=income.ID GROUP BY terminalCus,cexchName',
        table_refs=('receivables','income'),sql_sha256='source-hash'))
    assert ar in result.schema_refs
