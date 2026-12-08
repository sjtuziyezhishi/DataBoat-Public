from copy import deepcopy
from pathlib import Path
import json
import pytest
from report_agent.knowledge.store import KnowledgeStore
from report_agent.knowledge.integration import attach_confirmed_knowledge
from report_agent.requirements.contracts import artifact_hash
from report_agent.requirements.generation import propose_query_contract,generate_sql
from tests.report_agent.test_requirement_generation import candidate,registry,plan,Client
from tests.report_agent.test_requirements_contracts import valid_requirement

def inputs(tmp_path):
 req=valid_requirement();req['scope']['organization']={'state':'confirmed','value':'org'}
 c=candidate();c['requirement_sha256']=artifact_hash(req);c['sha256']=artifact_hash(c)
 reg=registry();reg['schema_sha256']='a'*64
 store=KnowledgeStore(tmp_path/'semantic.sqlite')
 row=dict(entry_id='amount-rule',version=1,term='amount',kind='formula',role='finance',reviewer='Synthetic curator',status='approved',source_id=reg['source_id'],organization='org',schema_sha256='a'*64,valid_from='2026-01-01',raw_feedback_refs=['synthetic:feedback:1'],scope=['field:amount'],content={'rule':'Keep negative amounts; never replace NULL by zero'})
 return req,c,reg,store,row

def attach(req,c,reg,store,**kw):return attach_confirmed_knowledge(c,req,reg,store,'2026-11-17',**kw)

def test_unrelated_scope_not_reused(tmp_path):
 req,c,reg,store,row=inputs(tmp_path);store.put({**row,'scope':['field:unrelated']})
 assert attach(req,c,reg,store)['knowledge_entries']==[]

def test_conflicting_rules_not_arbitrarily_sent_to_model(tmp_path):
 req,c,reg,store,row=inputs(tmp_path);store.put(row);store.put({**row,'entry_id':'other','content':{'rule':'Contradictory rule'}})
 got=attach(req,c,reg,store)
 assert got['knowledge_entries']==[] and got['knowledge_conflicts']
 assert got['knowledge_use_receipt'] is None

def test_both_planner_and_sql_receive_exact_rule_and_version(tmp_path):
 req,c,reg,store,row=inputs(tmp_path);saved=store.put(row);frozen=attach(req,c,reg,KnowledgeStore(store.path))
 planner=Client(plan());proposal=propose_query_contract(req,frozen,reg,planner)
 visible=planner.calls[0][2]['candidate']['knowledge_entries'][0]
 assert visible['content']['rule']==row['content']['rule']
 assert visible['sha256']==saved['sha256']
 frozen['query_contract']=proposal['query_contract'];frozen['sha256']=artifact_hash(frozen)
 confirmation=dict(report_id=req['report_id'],revision_id=req['revision_id'],requirement_sha256=artifact_hash(req),candidate_sha256=frozen['sha256'],approved_scopes={'finance':['report'],'it':['report']});confirmation['sha256']=artifact_hash(confirmation)
 model=Client(dict(sql='SELECT o.Amount AS amount FROM dbo.Orders AS o',pending=[],implemented_field_ids=['amount']))
 result=generate_sql(req,frozen,confirmation,model)
 assert model.calls[0][2]['candidate']['knowledge_entries'][0]['content']['rule']==row['content']['rule']
 assert result['knowledge_usage']['entry_versions'][0]['sha256']==saved['sha256']
 assert result['knowledge_usage']['automatic_business_approval'] is False

def test_explicit_scope_binding_reuses_migration_rule_for_new_html_field(tmp_path):
 req,c,reg,store,row=inputs(tmp_path);store.put({**row,'scope':['legacy:amount']})
 assert attach(req,c,reg,store)['knowledge_entries']==[]
 got=attach(req,c,reg,store,scope_bindings={'legacy:amount':['field:amount']})
 assert len(got['knowledge_entries'])==1



from tests.report_agent.test_html_report_workflow import job,approve,Model

def test_reopened_repository_reaches_model_sql_and_html(job):
    from report_agent.requirements.workflow import run_job
    config=json.loads(job.read_text(encoding='utf8'));source=Path(config['candidate'])
    req=json.loads(Path(config['requirement']).read_text(encoding='utf8'));c=json.loads(source.read_text(encoding='utf8'))
    store=KnowledgeStore(job.parent/'shared-semantic.sqlite')
    saved=store.put(dict(entry_id='preserve-order-format',version=1,term='编号',kind='term',role='it',reviewer='Synthetic curator',status='approved',source_id='synthetic',organization='demo',schema_sha256='a'*64,valid_from='2026-01-01',raw_feedback_refs=['synthetic:answer:1'],scope=['field:order_number'],content={'rule':'Preserve hyphens in order identifiers'}))
    c=attach_confirmed_knowledge(c,req,{'source_id':'synthetic','schema_sha256':'a'*64},KnowledgeStore(store.path),'2026-11-17')
    source.write_text(json.dumps(c),encoding='utf8');approve(job)
    class Recorder(Model):
        def invoke(self,*args):
            visible=args[2]['candidate']['knowledge_entries'][0]
            assert visible['content']['rule']=='Preserve hyphens in order identifiers'
            assert visible['sha256']==saved['sha256']
            return super().invoke(*args)
    result=run_job(job,stage='all',client=Recorder(),fetch=lambda *_:[{'order_number':'ORD-1'}])
    assert result['state']=='html_ready' and not result['business_approved']
    assert 'ORD-1' in Path(result['html']).read_text(encoding='utf8')
    snapshot=json.loads(Path(result['semantic_knowledge_snapshot']).read_text(encoding='utf8'))
    assert snapshot['entries'][0]['sha256']==saved['sha256']


@pytest.mark.parametrize('binding',[{'old':['field:missing']},{'old':[{}]},{'old':'field:amount'}])
def test_invalid_scope_translation_is_rejected(tmp_path,binding):
    req,c,reg,store,row=inputs(tmp_path);store.put(row)
    with pytest.raises(ValueError,match='scope bindings'):attach(req,c,reg,store,scope_bindings=binding)

def test_revocation_not_reused_by_new_html_candidate(tmp_path):
    req,c,reg,store,row=inputs(tmp_path);store.put(row)
    first=attach(req,c,reg,store);store.put({**row,'version':2,'status':'revoked'})
    second=attach(req,c,reg,KnowledgeStore(store.path))
    assert not second['knowledge_entries'] and first['sha256']!=second['sha256']


def test_conflict_stays_pending_even_when_model_ignores_it(tmp_path):
    req,c,reg,store,row=inputs(tmp_path);store.put(row);store.put({**row,'entry_id':'other','content':{'rule':'Different'}})
    c=attach(req,c,reg,store);data=plan();data['pending']=[]
    result=propose_query_contract(req,c,reg,Client(data))
    assert any('semantic' in item.lower() for item in result['pending'])
