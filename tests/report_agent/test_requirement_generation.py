from copy import deepcopy
from types import SimpleNamespace
import pytest
from report_agent.requirements.contracts import artifact_hash
from report_agent.requirements.generation import propose_query_contract, generate_sql
from tests.report_agent.test_requirements_contracts import valid_requirement


class Client:
    def __init__(self,data):self.data=data;self.calls=[]
    def invoke(self,*args):
        self.calls.append(args)
        return SimpleNamespace(data=deepcopy(self.data),usage={'input_tokens':1,'output_tokens':2})


def registry():
    return dict(source_id='registered',database='Synthetic',password='SENSITIVE',resources=[
        dict(database='Synthetic',schema='dbo',table='Orders',source_sha256='a'*64,provenance='PRIVATE',
             columns=[{'name':'Amount','type':'decimal'}])])


def candidate():
    req=valid_requirement()
    value=dict(report_id=req['report_id'],revision_id=req['revision_id'],requirement_sha256=artifact_hash(req),
               schema_records={},fields=[],missing=[])
    return {**value,'sha256':artifact_hash(value)}


def plan():
    return dict(projections=[dict(field_id='amount',expression='o.Amount',type='decimal')],
                source={'table':'dbo.Orders','alias':'o'},joins=[],predicates=[],group_by=[],order_by=[],distinct=False,
                business_top=None,pending=['Business semantics require confirmation'])


def test_proposal_frozen_trusted_contract_and_payload_boundary():
    client=Client(plan())
    result=propose_query_contract(valid_requirement(),candidate(),registry(),client)
    contract=result['query_contract']
    assert contract['columns']==[{'name':'amount','type':'decimal'}]
    assert contract['resources']==registry()['resources']
    assert contract['projection_expressions']=={'amount':'o.Amount'}
    payload=str(client.calls[0][2])
    assert 'SENSITIVE' not in payload and 'PRIVATE' not in payload and 'provenance' not in payload
    assert result['usage']['input_tokens']==1


def test_missing_projection_is_saved_as_incomplete_plan_not_generic_validation_error():
    p=plan();p['projections']=[]
    result=propose_query_contract(valid_requirement(),candidate(),registry(),Client(p))
    assert result['query_contract'] is None and result['semantic_status']=='needs_evidence'
    assert result['missing_field_ids']==['amount']


def test_unique_registered_database_resolves_omitted_catalog_not_gateway_default():
    r=registry();r['database']='Gateway'
    result=propose_query_contract(valid_requirement(),candidate(),r,Client(plan()))
    assert result['query_contract']['resources'][0]['database']=='Synthetic'
    assert 'Synthetic.dbo.Orders' in result['sql_proposal']


def test_raw_paid_response_survives_validation_failure(tmp_path):
    import json
    client=Client({'invalid':'response'})
    client.config=SimpleNamespace(audit_directory=tmp_path)
    with pytest.raises(ValueError):
        propose_query_contract(valid_requirement(),candidate(),registry(),client)
    receipts=list((tmp_path/'responses').glob('*.json'))
    assert len(receipts)==1
    receipt=json.loads(receipts[0].read_text(encoding='utf8'))
    assert receipt['data']=={'invalid':'response'}
    assert receipt['usage']=={'input_tokens':1,'output_tokens':2}
    assert receipt['stage']=='requirements_plan'
    assert 'SENSITIVE' not in receipts[0].read_text(encoding='utf8')


def test_route_evidence_is_bound_without_leaking_private_paths():
    from report_agent.requirements.generation import source_identity
    runtime=dict(profile_id='reader',expected_address='192.0.2.1',
                 remote_resource_routes=[{'proof':'/PRIVATE/proof.json','sha256':'a'*64}])
    first=source_identity(runtime)
    assert first['routing_sha256']==artifact_hash({'routes':runtime['remote_resource_routes']})
    assert 'PRIVATE' not in str(first)
    runtime['remote_resource_routes'][0]['sha256']='b'*64
    assert source_identity(runtime)!=first


def test_human_selected_column_is_sent_to_model_and_enforced():
    c=candidate();ref='schema:u9:column:dbo.Orders.Amount'
    c['fields']=[{'field_id':'amount','alternatives':[{'ref_id':ref,'name':'Amount',
                  'table_ref':'schema:u9:table:dbo.Orders'}]}]
    c['selected_fields']={'amount':ref};c['sha256']=artifact_hash(c)
    client=Client(plan());propose_query_contract(valid_requirement(),c,registry(),client)
    assert client.calls[0][2]['candidate']['selected_fields']=={'amount':ref}
    r=registry();r['resources'][0]['columns'].append({'name':'Other','type':'decimal'})
    wrong=plan();wrong['projections'][0]['expression']='o.Other'
    with pytest.raises(ValueError,match='selected') as error:
        propose_query_contract(valid_requirement(),c,r,Client(wrong))
    assert error.value.field_issues[0]['field_id']=='amount'
    assert error.value.field_issues[0]['severity']=='error'
    assert '原标注已保留' in error.value.field_issues[0]['message']


@pytest.mark.parametrize('change',[
    lambda p:p['source'].update(table='dbo.Secret'),
    lambda p:p['projections'][0].update(field_id='wrong'),
    lambda p:p['projections'][0].update(expression='o.Missing'),
    lambda p:p['source'].update(alias='o;DELETE FROM dbo.Orders'),
])
def test_unregistered_or_malformed_plan_rejected(change):
    data=plan();change(data)
    with pytest.raises(ValueError):propose_query_contract(valid_requirement(),candidate(),registry(),Client(data))


def test_sql_cannot_generate_without_confirmation():
    client=Client({})
    with pytest.raises(ValueError):generate_sql(valid_requirement(),candidate(),None,client)
    assert client.calls==[]

def confirmed_candidate():
    req=valid_requirement()
    proposal=propose_query_contract(req,candidate(),registry(),Client(plan()))
    frozen={**candidate(),'query_contract':proposal['query_contract']}
    frozen['sha256']=artifact_hash(frozen)
    confirmation=dict(report_id=req['report_id'],revision_id=req['revision_id'],requirement_sha256=artifact_hash(req),
                      candidate_sha256=frozen['sha256'],approved_scopes={'finance':['report'],'it':['report']})
    confirmation['sha256']=artifact_hash(confirmation)
    return req,frozen,confirmation


def test_confirmed_generation_uses_frozen_contract_only():
    req,frozen,confirmation=confirmed_candidate()
    client=Client(dict(sql='SELECT o.Amount AS amount FROM dbo.Orders AS o',pending=[],implemented_field_ids=['amount']))
    result=generate_sql(req,frozen,confirmation,client)
    assert result['stage']=='requirements_sql'
    assert result['candidate_sha256']==frozen['sha256']
    assert 'PRIVATE' not in str(client.calls[0][2])
    assert 'source_sha256' not in str(client.calls[0][2])


@pytest.mark.parametrize('mutation',[
    lambda c:c.update(candidate_sha256='a'*64),
    lambda c:c['approved_scopes'].update(it=[]),
])
def test_stale_or_partial_confirmation_never_calls_model(mutation):
    req,frozen,confirmation=confirmed_candidate()
    mutation(confirmation);confirmation['sha256']=artifact_hash(confirmation)
    client=Client({})
    with pytest.raises(ValueError):generate_sql(req,frozen,confirmation,client)
    assert client.calls==[]


def test_oversized_input_rejected_before_call():
    req=valid_requirement();req['fields'][0]['meaning']='中'*400000
    frozen=candidate();frozen['requirement_sha256']=artifact_hash(req);frozen['sha256']=artifact_hash(frozen)
    client=Client(plan())
    with pytest.raises(Exception,match='limit'):propose_query_contract(req,frozen,registry(),client)
    assert client.calls==[]


def test_candidate_gold_and_config_excluded_from_model():
    frozen=candidate();frozen.update(gold_sql='SECRET_GOLD',config={'password':'SECRET_PASSWORD'})
    frozen['sha256']=artifact_hash(frozen)
    client=Client(plan());propose_query_contract(valid_requirement(),frozen,registry(),client)
    assert 'SECRET' not in str(client.calls[0][2])


def test_order_and_source_contract_canonical():
    data=plan();data['order_by']=['o.Amount DESC'];data['business_top']=10
    result=propose_query_contract(valid_requirement(),candidate(),registry(),Client(data))
    assert result['query_contract']['order_by']==['o.amount DESC']
    assert result['query_contract']['source_expression']=='dbo.orders AS o'
    assert result['query_contract']['business_top']==10

def test_model_response_shape_is_rechecked():
    data=plan();data['distinct']='yes'
    with pytest.raises(ValueError):propose_query_contract(valid_requirement(),candidate(),registry(),Client(data))

def test_predicate_conjunctions_match_execution_contract():
    data=plan();data['predicates']=['o.Amount > 0 AND o.Amount < 10']
    result=propose_query_contract(valid_requirement(),candidate(),registry(),Client(data))
    assert result['query_contract']['required_predicates']==['o.amount > 0','o.amount < 10']

def test_runtime_identity_is_frozen_and_changes_contract_hash():
    first=registry();first.update(profile_id='readonly-profile',expected_address='192.0.2.1')
    client=Client(plan())
    contract=propose_query_contract(valid_requirement(),candidate(),first,client)['query_contract']
    assert contract['source_identity']=={'profile_id':'readonly-profile','expected_address':'192.0.2.1'}
    assert contract['source_identity_sha256']==artifact_hash(contract['source_identity'])
    assert client.calls[0][2]['registry']['source_identity']==contract['source_identity']
    changed={**first,'expected_address':'192.0.2.2'}
    next_contract=propose_query_contract(valid_requirement(),candidate(),changed,Client(plan()))['query_contract']
    assert artifact_hash(contract)!=artifact_hash(next_contract)
    assert next_contract['source_identity_sha256']!=contract['source_identity_sha256']


def test_missing_runtime_identity_has_explicit_digest():
    contract=propose_query_contract(valid_requirement(),candidate(),registry(),Client(plan()))['query_contract']
    assert contract['source_identity']=={}
    assert contract['source_identity_sha256']==artifact_hash({})


def test_binary_projection_is_rejected_for_mvp():
    data=plan();data['projections'][0]['type']='binary'
    with pytest.raises(ValueError):propose_query_contract(valid_requirement(),candidate(),registry(),Client(data))


def test_partial_runtime_identity_is_rejected_before_model():
    config=registry();config['profile_id']='readonly-profile'
    client=Client(plan())
    with pytest.raises(ValueError,match='identity'):
        propose_query_contract(valid_requirement(),candidate(),config,client)
    assert client.calls==[]

def test_profile_change_invalidates_identity_even_with_same_source_id():
    first={**registry(),'profile_id':'readonly-one','expected_address':'192.0.2.1'}
    changed={**first,'profile_id':'readonly-two'}
    original=propose_query_contract(valid_requirement(),candidate(),first,Client(plan()))['query_contract']
    drift=propose_query_contract(valid_requirement(),candidate(),changed,Client(plan()))['query_contract']
    assert original['source_id']==drift['source_id']
    assert original['source_identity_sha256']!=drift['source_identity_sha256']
