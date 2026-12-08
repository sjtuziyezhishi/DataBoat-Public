import json
import pytest
from report_agent.agents.codex_exec import CodexExecClient
from report_agent.agents.payload_transport import factor_schema_records,restore_schema_records

@pytest.mark.parametrize('size',[20,60000])
def test_prompt_accepts_already_factored_schema_losslessly(size):
 raw={'candidate':{'schema_records':[{'name':str(i),'shared':'same','description':str(i)+'x'*size} for i in range(8)]}}
 compact=factor_schema_records(raw)
 prompt=CodexExecClient._build_prompt('test',compact)
 value=json.loads(prompt.split('INPUT JSON:\n',1)[1])
 assert restore_schema_records(value)==raw
 assert CodexExecClient._build_prompt('test',raw)==prompt


def test_incomplete_model_plan_is_not_misreported_as_invalid_sql():
 from report_agent.requirements.generation import incomplete_plan_reason
 assert incomplete_plan_reason({'source':{'table':'','alias':''},'pending':['Missing join rules'],'projections':[]})
 assert incomplete_plan_reason({'source':{'table':'Warehouse.dbo.T','alias':'t'},'pending':['Join unknown'],'projections':[{'expression':'[Warehouse].[dbo].[Other].[Code]'}]})
 assert not incomplete_plan_reason({'source':{'table':'Warehouse.dbo.T','alias':'t'},'pending':[],'projections':[{'expression':'t.Code'}]})

def test_incomplete_plan_never_produces_executable_contract():
 from tests.report_agent.test_requirement_generation import plan,registry,candidate,Client
 from tests.report_agent.test_requirements_contracts import valid_requirement
 from report_agent.requirements.generation import propose_query_contract
 p=plan();p['source']={'table':'','alias':''}
 result=propose_query_contract(valid_requirement(),candidate(),registry(),Client(p))
 assert result['semantic_status']=='needs_evidence'
 assert result['query_contract'] is None and result['sql_proposal'] is None and result['pending']
 p['projections'][0]['field_id']='invented_field'
 with pytest.raises(ValueError):propose_query_contract(valid_requirement(),candidate(),registry(),Client(p))
