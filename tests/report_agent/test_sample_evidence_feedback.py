import hashlib
import pytest
from report_agent.evidence.index import EvidenceRecord,NormalizedEvidenceIndex
from report_agent.evidence.sample_feedback import freeze_sample_receipts

def fixture():
    t='schema:u9:table:dbo.orders';c='schema:u9:column:dbo.orders.DocNo'
    idx=NormalizedEvidenceIndex(1,(EvidenceRecord(t,'u9','orders','orders','',('order',),(),'catalog'),EvidenceRecord(c,'u9','DocNo','DocNo nvarchar',t,('doc',),(),'catalog')),{'u9':'catalog'},{'origin':'live-u9-catalog','live_schema_hash':'catalog'})
    sql='SELECT TOP (3) DocNo FROM dbo.orders'
    plan={'sql':sql,'schema_refs':[t,c],'max_rows':3,'scope':'bounded sample only, not full coverage'}
    receipt={'status':'ok','sql':sql,'query_sha256':hashlib.sha256(sql.encode()).hexdigest(),'rows':[{'DocNo':'P001'}],'collected_at':'2026-11-10T00:00:00Z'}
    return idx,plan,receipt

def test_actual_samples_reach_runtime_observations_with_provenance():
    idx,plan,receipt=fixture();out=freeze_sample_receipts(idx,[plan],[receipt])
    obs=out.config['runtime_observations']['observations'][0]
    assert obs['origin']=='readonly-probe'
    assert 'P001' in obs['metrics']['sample_rows_json']
    assert obs['schema_refs']==plan['schema_refs']
    assert out.index_hash!=idx.index_hash
    assert not idx.config.get('runtime_observations')


def test_bundle_hash_binds_accumulated_observations_deterministically():
    idx,plan,receipt=fixture()
    first=freeze_sample_receipts(idx,[plan],[receipt])
    packet=first.config['runtime_observations']
    body={k:v for k,v in packet.items() if k!='source_bundle_hash'}
    import json
    expected=hashlib.sha256(json.dumps(body,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    assert packet['source_bundle_hash']==expected
    assert freeze_sample_receipts(idx,[plan],[receipt]).index_hash==first.index_hash
    second=freeze_sample_receipts(first,[plan],[{**receipt,'collected_at':'2026-11-11T00:00:00Z'}])
    assert second.config['runtime_observations']['source_bundle_hash']!=expected
    assert len(second.config['runtime_observations']['observations'])==2


@pytest.mark.parametrize('mode',['planner_direct','expert'])
def test_samples_cross_formal_retrieval_preparation_and_model_boundary(mode):
    from types import SimpleNamespace
    from report_agent.evidence.retriever import EnterpriseEvidenceRetriever
    from report_agent.evidence.preparation import EvidencePreparationService,DataPreparationMode,build_codex_data_expert
    from report_agent.evidence.schema_scope import model_record_catalog
    from report_agent.execution.shared_validation import validated_supporting_refs
    from report_agent.orchestration.codex_factory import CodexAgentContext
    from report_agent.agents.base import AgentResult
    from report_agent.domain.artifacts import ModelUsage
    idx,plan,receipt=fixture();idx=freeze_sample_receipts(idx,[plan],[receipt])
    packet=idx.config['runtime_observations']
    observation_id=packet['observations'][0]['observation_id']
    dataset=SimpleNamespace(kind='sql',name='orders',parameters=(),table_refs=('orders',),
        source_sql='SELECT DocNo FROM orders',dataset_id='dataset-001',sql_sha256='source')
    retriever=EnterpriseEvidenceRetriever(idx,{},retrieval_budget=40)
    candidates=retriever.retrieve_dataset('r',dataset)
    class Expert:
        def run(self,payload):
            return AgentResult(SimpleNamespace(report_id='r',candidate_snapshot_hash=candidates.snapshot_hash,
                selected_schema_refs=candidates.schema_refs,selected_mapping_refs=(),selected_skill_refs=(),
                evidence_refs=candidates.schema_refs,unresolved_questions=()),ModelUsage('data_expert',0,0))
    prepared=EvidencePreparationService(retriever,Expert()).prepare_candidates(DataPreparationMode(mode),candidates,'orders')
    refs=prepared.pack.selected_schema_refs if mode=='expert' else prepared.pack.candidate_schema_refs
    assert validated_supporting_refs(packet,refs)=={observation_id}
    catalog=model_record_catalog(idx,refs)
    # Constructor itself performs the same supporting evidence validation before
    # any live expert call; a dummy client is sufficient here.
    build_codex_data_expert(object(),'r',record_catalog=catalog,runtime_observations=packet)
    context=CodexAgentContext('r','migration','U9',evidence_pack=prepared.pack,
        evidence={'record_catalog':catalog,'runtime_observations':packet})
    for role in ['planner','worker','monolithic','reviewer']:
        actual=context.to_dict(role)['evidence']['runtime_observations']
        assert actual['source_bundle_hash']==packet['source_bundle_hash']
        assert [o['observation_id'] for o in actual['observations']]==[observation_id]


def test_freezer_rejects_incomplete_supporting_provenance():
    idx,plan,receipt=fixture()
    with pytest.raises(ValueError,match='supporting evidence contract'):
        freeze_sample_receipts(idx,[{**plan,'scope':''}],[receipt])

@pytest.mark.parametrize('changed',[{'status':'failed'},{'query_sha256':'wrong'},{'rows':[{}]*4},{'sql':'DELETE FROM dbo.orders'}])
def test_mismatched_or_unbounded_receipt_is_not_frozen(changed):
    idx,plan,receipt=fixture()
    with pytest.raises(ValueError):freeze_sample_receipts(idx,[plan],[{**receipt,**changed}])
