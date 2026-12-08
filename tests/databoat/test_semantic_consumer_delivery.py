"""Synthetic client-boundary evidence only; no model/network/enterprise SQL."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.semantics.validation import fingerprint


def content():
    return dict(rule='Preserve NULL and negative amounts', table='dbo.Orders', column='Amount',
        expression='o.Amount', formula='amount', predicate='o.Org = @org', join='o.ID = l.OrderID',
        statement='A confirmed definition', meaning='amount', semantic_version=1,
        concept_id='demo.amount', aliases=['invoice amount'], domain='finance',
        definition={'statement':'Amount in original currency', 'unit':'currency',
            'grain':{'entity':'order'}, 'evidence':{'path':'C:\\private\\original.json'},
            'reviewer':'PRIVATE_REVIEWER'}, conditions=[{'field':'status','operator':'eq','value':'posted'}],
        time_basis={'field':'posting_date','meaning':'Posting date'}, null_policy='preserve',
        raw_original='PRIVATE_ORIGINAL', authorization={'owner':'PRIVATE_OWNER'},
        raw_feedback_refs=['C:\\private\\feedback.json'])


def test_shared_projection_is_structured_allowlisted_bounded_and_fingerprinted(tmp_path):
    assert importlib.util.find_spec('core.semantics.projection'), 'shared safe projection is missing'
    from core.semantics.projection import project_content, project_entries
    from tests.report_agent.test_html_semantic_repository import inputs
    req,c,reg,store,row=inputs(tmp_path)
    row['content']=content(); saved=store.put(row)
    public=project_content(row['content'])
    for key in ('rule','table','column','expression','formula','predicate','join','statement','meaning',
                'semantic_version','concept_id','aliases','domain','conditions','null_policy','time_basis'):
        assert public[key]==row['content'][key]
    assert public['definition']=={'statement':'Amount in original currency','unit':'currency','grain':{'entity':'order'}}
    projected=project_entries([saved])
    assert projected['sha256']==fingerprint(projected['entries'])
    assert projected['entries'][0]['content']==public
    assert 'PRIVATE_' not in json.dumps(projected)
    assert 'private' not in json.dumps(projected)
    with pytest.raises(ValueError,match='budget'):
        project_content({'definition':'x'*70000})


@pytest.mark.parametrize('statement',[
    r'See(C:\private\original.json)',
    r'定义（C:\private\original.json）',
    r'定义“C:/example/original.json”',
    r"Quoted 'D:\private\original.json'",
    r'See(\\server\private\original.json)',
    '/data/enterprise-local/answers.json',
]+['定义（/'+root+'/private-answer.json）' for root in (
    'root','home','private','tmp','data','mnt','srv','var','opt','workspace','Users')])
def test_private_absolute_paths_in_business_strings_fail_closed(statement):
    from core.semantics.projection import project_content
    with pytest.raises(ValueError,match='Private filesystem path'):
        project_content({'definition':{'statement':statement}})


@pytest.mark.parametrize('statement',[
    '金额单位：人民币/元', '业务比率为1/6/12', '分段比率 /1/6/12',
    'Calendar date 2026/11/26', 'Measured in kg/m^3 and m/s',
    'Amount/quantity = unit price', '定义（保留NULL，不替换为0）',
    'Current rate at https://example.com/data/units',
])
def test_business_units_ratios_and_plain_strings_remain_unchanged(statement):
    from core.semantics.projection import project_content
    assert project_content({'statement':statement})=={'statement':statement}


def test_html_planner_receipt_matches_actual_client_payload_and_compilation(tmp_path):
    from tests.report_agent.test_html_semantic_repository import inputs,attach
    from tests.report_agent.test_requirement_generation import Client,plan
    from report_agent.requirements.generation import propose_query_contract
    req,c,reg,store,row=inputs(tmp_path); row['content']=content(); saved=store.put(row)
    frozen=attach(req,c,reg,store); client=Client(plan())
    result=propose_query_contract(req,frozen,reg,client)
    visible=client.calls[0][2]['candidate']['knowledge_entries']
    assert visible[0]['content'].get('definition',{}).get('unit')=='currency'
    assert 'PRIVATE_' not in json.dumps(client.calls)
    receipts=result['knowledge_delivery']
    invoke=next(event for event in receipts if event['outcome']=='invoke_returned')
    assert invoke['payload_sha256']==fingerprint(client.calls[0][2])
    assert invoke['projection_sha256']==fingerprint(visible)
    assert invoke['entries']==[{'entry_id':saved['entry_id'],'version':saved['version'],'sha256':saved['sha256']}]
    assert any(event['outcome']=='contract_compiled' for event in receipts)
    assert all(event['business_approved'] is False for event in receipts)


def test_qa_delivery_is_persisted_and_distinguishes_invocation_from_execution(tmp_path):
    from tests.databoat.test_qa_workflow import setup_job,Client
    from apps.data_qa.service import run_job
    path,job,runtime,contract,knowledge,store,saved=setup_job(tmp_path)
    entry={k:v for k,v in saved.items() if k not in {'created_at','sha256'}}
    entry.update(version=2,content=content()); store.put(entry)
    client=Client()
    result=run_job(path,client=client,fetch=lambda *_: (_ for _ in ()).throw(TimeoutError()))
    assert result['state']=='unknown_execution'
    payload=client.calls[0][2]
    assert 'PRIVATE_' not in json.dumps(payload)
    assert payload['knowledge']['entries'][0]['content']['definition']['unit']=='currency'
    events=result['knowledge_delivery']
    assert [e['outcome'] for e in events]==['invoke_returned','contract_compiled']
    assert events[0]['payload_sha256']==fingerprint(payload)
    persisted=[json.loads(p.read_text(encoding='utf8')) for p in (Path(job['output'])/'semantic-delivery').glob('*.json')]
    assert persisted==events or sorted(e['sha256'] for e in persisted)==sorted(e['sha256'] for e in events)


@pytest.mark.parametrize('failure',['model','conflict','initialization'])
def test_qa_has_no_successful_delivery_before_client_return(tmp_path,monkeypatch,failure):
    from tests.databoat.test_qa_workflow import setup_job,Client
    from apps.data_qa import service
    path,job,runtime,contract,knowledge,store,saved=setup_job(tmp_path)
    client=Client(error=TimeoutError() if failure=='model' else None)
    if failure=='conflict':
        entry={k:v for k,v in saved.items() if k not in {'created_at','sha256'}}
        store.put({**entry,'entry_id':'conflict','content':{'column':'Other'}})
    if failure=='initialization':
        monkeypatch.setattr(service,'_client',lambda *_: (_ for _ in ()).throw(RuntimeError()))
    result=service.run_job(path,live=failure=='initialization',client=None if failure=='initialization' else client,fetch=lambda *_: [])
    assert result.get('knowledge_delivery',[])==[]
    assert not list((Path(job['output'])/'semantic-delivery').glob('*.json'))
    if failure!='model': assert client.calls==[]


def test_cpt_stage_receipt_is_created_at_actual_client_return(tmp_path):
    from tests.report_agent.test_html_semantic_repository import inputs
    from tests.report_agent.test_codex_stage import StubClient
    from report_agent.agents.codecs import SQL_CANDIDATE_CODEC
    from report_agent.agents.codex_stage import CodexStageAgent
    from report_agent.knowledge.migration import retrieve_migration_knowledge
    req,c,reg,store,row=inputs(tmp_path); row['content']=content(); store.put(row)
    request=dict(database=store.path,terms=['amount'],source_id=reg['source_id'],organization='org',
        schema_sha256='a'*64,on_date='2026-11-24',scope=['field:amount'])
    retrieved=retrieve_migration_knowledge(request,'demo',record_use=False)
    client=StubClient(dict(report_id='demo',sql='SELECT 1',dialect='tsql',assumptions=[],version=1))
    client.config=SimpleNamespace(audit_directory=tmp_path/'audit')
    stage=CodexStageAgent('worker','Synthetic fixture',SQL_CANDIDATE_CODEC,client,
        context={'report_id':'demo','human_guides':retrieved['guides']})
    assert not (tmp_path/'audit'/'semantic-delivery').exists()
    stage.run({'report_id':'demo'})
    assert 'PRIVATE_' not in json.dumps(client.calls)
    events=[json.loads(p.read_text(encoding='utf8')) for p in (tmp_path/'audit'/'semantic-delivery').glob('*.json')]
    assert len(events)==1 and events[0]['outcome']=='invoke_returned'
    assert events[0]['payload_sha256']==fingerprint(client.calls[0][2])
    assert events[0]['consumer']=='report_migration'


def business_definition():
    value=dict(entry_id='business.demo.amount',version=1,term='amount',kind='term',
        scope=['concept:demo.amount'],status='approved',aliases=['value'],concept_id='demo.amount',
        content={'definition':{'statement':'Amount uses original currency','null_policy':'preserve'}},
        technical_binding={'status':'pending','physical_refs':[]},authorizations={'owner':'PRIVATE_OWNER'},
        evidence={'original':'C:\\private\\answer.json','reviewer':'PRIVATE_REVIEWER'})
    return {**value,'sha256':fingerprint(value)}


def test_business_definition_without_physical_binding_reaches_html_and_receipt(tmp_path):
    from tests.report_agent.test_html_semantic_repository import inputs
    from tests.report_agent.test_requirement_generation import Client,plan
    from report_agent.requirements.contracts import artifact_hash
    from report_agent.requirements.generation import propose_query_contract
    req,c,reg,store,row=inputs(tmp_path)
    definition=business_definition(); c['business_knowledge']=[definition];c['sha256']=artifact_hash(c)
    client=Client(plan()); result=propose_query_contract(req,c,reg,client)
    visible=client.calls[0][2]['candidate']['business_knowledge']
    assert visible[0]['technical_binding']=={'status':'pending'}
    assert visible[0]['physical_execution_approved'] is False
    assert visible[0]['business_approved'] is False
    assert visible[0]['content']['definition']['statement']=='Amount uses original currency'
    assert visible[0]['aliases']==['value']
    assert 'PRIVATE_' not in json.dumps(client.calls)
    event=next(e for e in result['knowledge_delivery'] if e['outcome']=='invoke_returned')
    assert event['projection_sha256']==fingerprint(visible)
    assert result['knowledge_usage']['business_definition_versions']==event['entries']


def test_client_return_with_rejected_output_keeps_only_invocation_evidence(tmp_path):
    from tests.databoat.test_qa_workflow import setup_job,Client
    from apps.data_qa.service import run_job
    path,job,*_=setup_job(tmp_path)
    client=Client(response={'sql':'DELETE FROM dbo.Orders','pending':[]})
    result=run_job(path,client=client,fetch=lambda *_: pytest.fail('Invalid SQL reached execution'))
    assert result['state']=='query_rejected'
    assert [e['outcome'] for e in result['knowledge_delivery']]==['invoke_returned']


def test_budget_failure_and_client_failure_do_not_claim_delivery(tmp_path):
    from tests.databoat.test_qa_workflow import Client
    from report_agent.requirements.generation import _invoke
    from report_agent.agents.base import DeterministicHardFailure
    from core.semantics.projection import project_entries
    public=project_entries([business_definition()])['entries']
    client=Client();client.config=SimpleNamespace(audit_directory=tmp_path/'audit')
    deliveries=[]
    with pytest.raises((ValueError,DeterministicHardFailure),match='limit'):
        _invoke(client,'requirements_plan',{'candidate':{'business_knowledge':public},'too_large':'x'*1100000},
                {'type':'object','properties':{},'required':[]},delivery_sink=deliveries)
    assert client.calls==[] and deliveries==[]
    assert not (tmp_path/'audit'/'semantic-delivery').exists()
    client.error=TimeoutError()
    with pytest.raises(TimeoutError):
        _invoke(client,'requirements_plan',{'candidate':{'business_knowledge':public}},
                {'type':'object','properties':{},'required':[]},delivery_sink=deliveries)
    assert deliveries==[] and not (tmp_path/'audit'/'semantic-delivery').exists()


def test_receipt_binds_payload_before_a_client_mutates_its_argument(tmp_path):
    from tests.databoat.test_qa_workflow import setup_job,Client
    from apps.data_qa.service import run_job
    path,*_=setup_job(tmp_path)
    class MutatingClient(Client):
        def invoke(self,stage,instructions,payload,schema):
            result=super().invoke(stage,instructions,payload,schema)
            payload['knowledge']['entries'][0]['content']['column']='MUTATED_AFTER_RECEIPT'
            return result
    client=MutatingClient();result=run_job(path,client=client,fetch=lambda *_: [])
    assert result['knowledge_delivery'][0]['payload_sha256']==fingerprint(client.calls[0][2])


def test_cpt_receipt_io_failure_is_hard_failure_after_one_client_return(tmp_path,monkeypatch):
    from tests.report_agent.test_html_semantic_repository import inputs
    from tests.report_agent.test_codex_stage import StubClient
    from report_agent.agents.codecs import SQL_CANDIDATE_CODEC
    from report_agent.agents.codex_stage import CodexStageAgent,RetryingStageAgent
    from report_agent.agents.base import DeterministicHardFailure
    from report_agent.knowledge.migration import retrieve_migration_knowledge
    from core.semantics import delivery
    req,c,reg,store,row=inputs(tmp_path);store.put(row)
    guides=retrieve_migration_knowledge(dict(database=store.path,terms=['amount'],source_id=reg['source_id'],
        organization='org',schema_sha256='a'*64,on_date='2026-11-24',scope=['field:amount']),
        'demo',record_use=False)['guides']
    client=StubClient(dict(report_id='demo',sql='SELECT 1',dialect='tsql',assumptions=[],version=1))
    client.config=SimpleNamespace(audit_directory=tmp_path/'audit')
    monkeypatch.setattr(delivery,'persist_delivery',lambda *_: (_ for _ in ()).throw(OSError()))
    agent=RetryingStageAgent(CodexStageAgent('worker','Synthetic',SQL_CANDIDATE_CODEC,client,
        context={'report_id':'demo','human_guides':guides}),retry_budget=1)
    with pytest.raises(DeterministicHardFailure,match='delivery'):
        agent.run({'report_id':'demo'})
    assert len(client.calls)==1
