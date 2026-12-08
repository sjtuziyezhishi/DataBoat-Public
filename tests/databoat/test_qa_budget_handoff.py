"""Synthetic budget handoff checks; no actual models or enterprise databases."""
import json
from pathlib import Path

import pytest

from apps.data_qa.service import run_job
from tests.databoat.test_qa_workflow import Client, SQL, setup_job, write


@pytest.mark.parametrize('maximum',[1,20,1000])
def test_transport_budget_is_explicit_and_keeps_the_original_question(tmp_path,maximum):
    path,job,runtime,contract,*_=setup_job(tmp_path)
    original_question='仍按同一已冻结契约列出相同字段，最多20行；这是同契约第二次读取。'
    job.update(question=original_question,max_rows=maximum);write(path,job)
    contract['business_top']=None;write(Path(job['query_contract']),contract)
    client=Client();seen=[]
    result=run_job(path,client=client,fetch=lambda sql,limit:seen.append((sql,limit)) or [{'order_number':'A'}])
    assert result['state']=='answered'
    stage,instructions,payload,_=client.calls[0]
    assert stage=='qa_sql' and payload['question']==original_question
    assert payload['execution_budget']=={'max_rows':maximum,'purpose':'transport_sample_only'}
    assert payload['query_contract']['business_top'] is None
    assert 'executor' in instructions and 'transport_sample_only' in instructions
    assert seen[0][1]==maximum+1
    assert 'TOP' not in client.response['sql']
    assert json.loads(Path(job['query_contract']).read_text())==contract


def test_existing_business_top_is_independent_of_smaller_transfer_budget(tmp_path):
    path,job,runtime,contract,*_=setup_job(tmp_path)
    contract['business_top']=5;write(Path(job['query_contract']),contract)
    original=SQL.replace('SELECT ','SELECT TOP (5) ',1)
    client=Client(response={'sql':original,'pending':[]})
    result=run_job(path,client=client,fetch=lambda sql,limit:[{'order_number':'A'},{'order_number':'B'}])
    assert result['state']=='answered' and result['row_count']==1
    assert result['snapshot']['complete'] is False
    assert client.calls[0][2]['execution_budget']=={'max_rows':1,'purpose':'transport_sample_only'}
    assert client.calls[0][2]['query_contract']['business_top']==5


@pytest.mark.parametrize('business_top,sql_top',[(None,20),(5,1),(5,None)])
def test_budget_never_permits_the_model_to_change_sql_business_top(tmp_path,business_top,sql_top):
    path,job,runtime,contract,*_=setup_job(tmp_path)
    contract['business_top']=business_top;write(Path(job['query_contract']),contract)
    sql=SQL if sql_top is None else SQL.replace('SELECT ',f'SELECT TOP ({sql_top}) ',1)
    client=Client(response={'sql':sql,'pending':[]})
    result=run_job(path,client=client,fetch=lambda *args:pytest.fail('Unconfirmed TOP must not execute'))
    assert result['state']=='query_rejected' and result['snapshot'] is None


@pytest.mark.parametrize('maximum',[0,-1,True,5001,20.0])
def test_invalid_budget_is_rejected_before_model_or_database(tmp_path,maximum):
    path,job,*_=setup_job(tmp_path);job['max_rows']=maximum;write(path,job)
    client=Client()
    with pytest.raises(ValueError,match='budget'):
        run_job(path,client=client,fetch=lambda *args:pytest.fail('Invalid budget must not execute'))
    assert client.calls==[]


def test_server_budget_projection_does_not_expose_runtime_or_accept_nested_override(tmp_path):
    path,job,*_=setup_job(tmp_path)
    job['execution_budget']={'max_rows':999999,'purpose':'BYPASS_SENTINEL'};write(path,job)
    client=Client()
    assert run_job(path,client=client,fetch=lambda *args:[])['state']=='answered'
    payload=client.calls[0][2]
    assert payload['execution_budget']=={'max_rows':1,'purpose':'transport_sample_only'}
    for sentinel in ('BYPASS_SENTINEL','private-secret-profile','do-not-send-to-model','192.0.2.1','profiles_file','reviewer'):
        assert sentinel not in json.dumps(payload)


def test_new_business_ranking_still_returns_pending_without_changing_the_contract(tmp_path):
    path,job,runtime,contract,*_=setup_job(tmp_path)
    job['question']='改为按金额排名，取最高的20个供应商';write(path,job)
    pending=['所需金额排名、供应商维度及业务TOP不在当前冻结契约中。']
    client=Client(response={'sql':'','pending':pending})
    result=run_job(path,client=client,fetch=lambda *args:pytest.fail('New ranking contract is not approved'))
    assert result['state']=='pending' and result['pending']==pending
    assert 'ranking' in client.calls[0][1]
    assert json.loads(Path(job['query_contract']).read_text())==contract
