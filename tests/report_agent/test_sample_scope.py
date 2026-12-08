from pathlib import Path
import pytest
from report_agent.portal.sample_scope import verified_sample_scope
from report_agent.requirements.contracts import artifact_hash

def test_measured_scope_is_bound_to_requirement_and_runtime(tmp_path):
 r={'scope':{'organization':{'state':'confirmed','value':'DEMO02'}}};runtime={'source_id':'test'}
 p=tmp_path/'proof.json';v={'requirement_sha256':artifact_hash(r),'runtime_sha256':artifact_hash(runtime),'organization':'DEMO02','scope_policy':{'scope':'organization','parameter':'org','table':'Warehouse.dbo.Inventory','column':'orgCode'},'observed_scope':[{'orgCode':'DEMO02','orgName':'Measured name'}]};p.write_text(__import__('json').dumps(v))
 job={'sample_scope_evidence':{'file':str(p),'sha256':artifact_hash(v)},'parameters':{'org':'DEMO02'}}
 assert verified_sample_scope(job,r,runtime)['column']=='orgCode'
 with pytest.raises(ValueError):verified_sample_scope(job,r,{'source_id':'changed'})
 v['organization']='OTHER';p.write_text(__import__('json').dumps(v))
 with pytest.raises(ValueError):verified_sample_scope(job,r,runtime)

def test_flat_source_scope_is_measured_not_hardcoded(tmp_path,monkeypatch):
 from report_agent.portal.sample_scope import measure_flat_sample_scope
 resource={'database':'OtherWarehouse','schema':'dbo','table':'DifferentReport','columns':[{'name':'orgCode'},{'name':'orgName'},{'name':'Item'}]}
 runtime={'resources':[resource]};candidate={'query_contract':{'resources':[resource],'required_joins':[]}}
 req={'scope':{'organization':{'state':'confirmed','value':'ORG-X'}}};job={'parameters':{'org':'ORG-X'}};queries=[]
 def fetch(sql,limit):queries.append(sql);assert limit==5;return [{'orgCode':'ORG-X','orgName':'Measured org'}]
 monkeypatch.setattr('report_agent.requirements.execution.native_fetcher',lambda _:fetch)
 binding=measure_flat_sample_scope(job,req,runtime,candidate,tmp_path)
 job['sample_scope_evidence']=binding
 assert verified_sample_scope(job,req,runtime)['table']=='OtherWarehouse.dbo.DifferentReport'
 assert "N'ORG-X'" in queries[0] and 'TOP (5)' in queries[0]
 candidate['query_contract']['required_joins']=['JOIN unknown']
 assert measure_flat_sample_scope(job,req,runtime,candidate,tmp_path) is None
 assert len(queries)==1


def test_proven_left_id_lookup_requires_unique_join_keys(tmp_path,monkeypatch):
 from report_agent.portal.sample_scope import measure_flat_sample_scope
 from report_agent.requirements.contracts import artifact_hash
 base={'database':'Warehouse','schema':'dbo','table':'OrderView','columns':[{'name':'orgCode'},{'name':'orgName'},{'name':'LineID'}]}
 line={'database':'Warehouse','schema':'dbo','table':'Line','columns':[{'name':'ID'},{'name':'Qty'}]}
 runtime={'resources':[base,line]};contract={'resources':[base,line],'source_expression':'Warehouse.dbo.OrderView AS s','required_joins':['LEFT JOIN Warehouse.dbo.Line AS j1 ON s.LineID=j1.ID']}
 candidate={'query_contract':contract,'execution_resolution':{'new_joins':True,'join_keys':[{'table':'Warehouse.dbo.Line','column':'ID','alias':'j1'}]}}
 req={'scope':{'organization':{'state':'confirmed','value':'DEMO02'}}};job={'parameters':{'org':'DEMO02'}};queries=[]
 def fetch(sql,limit):
  queries.append(sql)
  if 'COUNT_BIG' in sql:return []
  return [{'orgCode':'DEMO02','orgName':'Measured'}]
 monkeypatch.setattr('report_agent.requirements.execution.native_fetcher',lambda _:fetch)
 binding=measure_flat_sample_scope(job,req,runtime,candidate,tmp_path)
 assert binding and len(queries)==2
 evidence=__import__('json').loads(__import__('pathlib').Path(binding['file']).read_text())
 assert evidence['scope_policy']['join_contract_sha256']==artifact_hash(contract)
 monkeypatch.setattr('report_agent.requirements.execution.native_fetcher',lambda _:lambda sql,limit:[{'duplicate_count':2}] if 'COUNT_BIG' in sql else [{'orgCode':'DEMO02','orgName':'Measured'}])
 with pytest.raises(ValueError,match='unique'):measure_flat_sample_scope(job,req,runtime,candidate,tmp_path)


def test_unproven_joins_cannot_get_a_scope_fence(tmp_path,monkeypatch):
 from report_agent.portal.sample_scope import measure_flat_sample_scope
 calls=[];monkeypatch.setattr('report_agent.requirements.execution.native_fetcher',lambda _:lambda *args:calls.append(args))
 assert measure_flat_sample_scope({}, {}, {}, {'query_contract':{'required_joins':['LEFT JOIN anything'],'resources':[{}]}},tmp_path) is None
 assert calls==[]

def test_definition_proven_code_does_not_require_organization_name(tmp_path,monkeypatch):
 from report_agent.portal.sample_scope import measure_flat_sample_scope
 resource={'database':'Warehouse','schema':'dbo','table':'CodeView','columns':[{'name':'orgCode'},{'name':'Item'}]}
 runtime={'resources':[resource]};req={'scope':{'organization':{'state':'confirmed','value':'DEMO02'}}};job={'parameters':{'org':'DEMO02'}}
 proof={'source_ref':'schema:u9:column:dbo.Organization.Code','view_table':'Warehouse.dbo.CodeView','output_column':'orgCode','definition_sha256':'a'*64}
 candidate={'query_contract':{'resources':[resource],'required_joins':[]},'execution_resolution':{'scope_lineage':proof}}
 monkeypatch.setattr('report_agent.requirements.execution.native_fetcher',lambda _:lambda sql,limit:[{'orgCode':'DEMO02'}])
 binding=measure_flat_sample_scope(job,req,runtime,candidate,tmp_path)
 assert binding
 job['sample_scope_evidence']=binding
 assert verified_sample_scope(job,req,runtime)['column']=='orgCode'
 candidate['execution_resolution']={}
 assert measure_flat_sample_scope(job,req,runtime,candidate,tmp_path) is None
