"""Synthetic end-to-end preparation feedback through the public generation job."""
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace as N
from unittest.mock import patch
import hashlib,json
import pytest
from report_agent.domain.artifacts import ModelUsage
from report_agent.evidence.index import EvidenceRecord,NormalizedEvidenceIndex
from report_agent.migration.generation_job import generate_report

@dataclass
class SQL:
 sql:str
 assumptions:tuple=()
@dataclass
class Review:
 verdict:str='needs_human'
@dataclass
class Bundle:
 sql_candidate:SQL
 review_evidence:Review

@pytest.fixture
def job(tmp_path):
 raw=b'<WorkBook><TableDataMap><TableData name="detail"><Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>U8</DatabaseName></Connection><Query>SELECT TOP 10 code AS code FROM dbo.old_items</Query></TableData></TableDataMap><Report name="page"/></WorkBook>'
 (tmp_path/'source.cpt').write_bytes(raw)
 refs=['schema:u9:table:dbo.new_items','schema:u9:column:dbo.new_items.code']
 idx=NormalizedEvidenceIndex(1,tuple(EvidenceRecord(r,'u9','new_items' if i==0 else 'code','items','' if i==0 else refs[0],('items','code'),(),'fixture') for i,r in enumerate(refs)),{'u9':'fixture'},{})
 idx.save(tmp_path/'evidence.json')
 inventory=[{'TABLE_SCHEMA':'dbo','TABLE_NAME':'second_items','TABLE_TYPE':'BASE TABLE'}]
 (tmp_path/'inventory.json').write_text(json.dumps({'rows':inventory}))
 cfg={'report_id':'test','source_cpt':'source.cpt','source_sha256':hashlib.sha256(raw).hexdigest(),'evidence_index':'evidence.json','output':'run','target_connection':'TARGET_READONLY','codex_home':str(tmp_path/'auth'),'architecture':'monolithic_c','preparation':'planner_direct','model':'gpt-6.1-sol','reasoning':'medium','max_rows':10,'retrieval_budget':40,'table_budget':20,'max_schema_records':5000,'retry_budget':0,'evidence_feedback':{'enabled':True,'max_revisions':1,'inventory_file':'inventory.json','inventory_sha256':hashlib.sha256((tmp_path/'inventory.json').read_bytes()).hexdigest()}}
 (tmp_path/'job.json').write_text(json.dumps(cfg));return tmp_path,inventory

class Transport:
 def __init__(self):self.calls=[]
 def fetch(self,sql,limit):
  self.calls.append((sql,limit));assert 'INFORMATION_SCHEMA.COLUMNS' in sql
  return [{'TABLE_SCHEMA':'dbo','TABLE_NAME':'second_items','COLUMN_NAME':'code','DATA_TYPE':'varchar','ORDINAL_POSITION':1}]

class Client:
 config=N(audit_directory=None)
 def invoke(self,stage,instructions,payload,schema):
  assert stage=='evidence_feedback' and 'credentials_file' not in json.dumps(payload)
  return N(data={'action':'revise','tables':['dbo.second_items'],'scope':None,'proposals':[],'samples':[],'pending':['Business equivalence still unverified'],'rationale':'Discover missing captured relationship candidates'},usage=ModelUsage(stage,3,2),thread_id='test')

def result(sql,tokens,assumptions=()):return N(bundle=Bundle(SQL(sql,assumptions),Review()),total_tokens=tokens,usages=(),usage_complete=True)

def test_real_shared_feedback_service_changes_complete_evidence_then_reinvokes_generation(job):
 root,inventory=job;transport=Transport()
 first=result('SELECT TOP 10 code AS code FROM dbo.new_items',7,('Missing relationship evidence for join mapping',))
 second=result('SELECT TOP 10 code AS code FROM dbo.second_items',11)
 with patch('report_agent.migration.generation_job.CodexExecClient',return_value=Client()),patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
  factory.return_value.build.return_value.run.side_effect=[first,second]
  receipt=generate_report(root/'job.json',live=True,evidence_transport=transport,evidence_inventory=inventory)
 assert len(transport.calls)==1 and factory.call_count==2
 assert receipt['generation_tokens']==23 and receipt['evidence_revisions']==1
 assert b'dbo.second_items' in Path(receipt['delivery_file']).read_bytes()
 checkpoint=json.loads((root/'run/checkpoint.json').read_text())['items']['dataset-001']
 assert len(checkpoint['evidence_feedback']['attempts'])==2
 assert checkpoint['schema_refs']==['schema:u9:table:dbo.second_items','schema:u9:column:dbo.second_items.code'] or set(checkpoint['schema_refs'])=={'schema:u9:table:dbo.second_items','schema:u9:column:dbo.second_items.code'}
 assert (root/'run/evidence-feedback/dataset-001/revision-1/followup-index.json').exists()

def test_later_failure_retains_prior_sql_in_complete_template_and_precise_pending(job):
 root,inventory=job
 first=result('SELECT TOP 10 code AS code FROM dbo.new_items',7,('Missing relationship evidence for join mapping',))
 with patch('report_agent.migration.generation_job.CodexExecClient',return_value=Client()),patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
  factory.return_value.build.return_value.run.side_effect=[first,ValueError('later rejected')]
  receipt=generate_report(root/'job.json',live=True,evidence_transport=Transport(),evidence_inventory=inventory)
 assert b'dbo.new_items' in Path(receipt['delivery_file']).read_bytes()
 assert receipt['generation_tokens']==12
 checkpoint=json.loads((root/'run/checkpoint.json').read_text())['items']['dataset-001']
 assert checkpoint['evidence_feedback']['retained_prior_safe_attempt']
 # Prior known gap remains visible even when the final failure has no artifact.
 assert checkpoint['evidence_feedback']['attempts'][0]['result']['gap_decision']['conditions']
 assert receipt['all_business_data_implemented'] is False
 pending=json.loads((root/'run/pending-review.json').read_text())
 assert pending['datasets'][0]['evidence_feedback']['pending_conditions']

def test_feedback_inventory_tamper_rejects_before_model_or_queries(job):
 root,inventory=job;(root/'inventory.json').write_text('{}')
 with patch('report_agent.migration.generation_job.CodexExecClient') as model:
  with pytest.raises(ValueError,match='inventory fingerprint'):generate_report(root/'job.json',live=True,evidence_transport=Transport())
 model.assert_not_called()

def test_terminal_feedback_resume_is_file_only_and_does_not_overwrite_attempt_journals(job):
 root,inventory=job
 first=result('SELECT TOP 10 code AS code FROM dbo.new_items',7,('Missing relationship evidence for join mapping',))
 second=result('SELECT TOP 10 code AS code FROM dbo.second_items',11)
 with patch('report_agent.migration.generation_job.CodexExecClient',return_value=Client()),patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
  factory.return_value.build.return_value.run.side_effect=[first,second]
  receipt=generate_report(root/'job.json',live=True,evidence_transport=Transport(),evidence_inventory=inventory)
 before={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in (root/'run/evidence-feedback').rglob('*.json')}
 with patch('report_agent.migration.generation_job.CodexExecClient') as model:
  resumed=generate_report(root/'job.json',live=True,resume=True,evidence_transport=Transport(),evidence_inventory=inventory)
 model.assert_not_called();assert resumed==receipt
 assert before=={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in (root/'run/evidence-feedback').rglob('*.json')}

def test_standalone_owned_transport_closes_when_runtime_constructor_fails(job):
 root,inventory=job;p=root/'job.json';config=json.loads(p.read_text());config['evidence_feedback']['transport_config']='private.json';(root/'private.json').write_text(json.dumps({'base_url':'http://127.0.0.1:8899/decision','connection_name':'SOURCE','database':'fixture','credentials_file':'never-open-private.json'}));p.write_text(json.dumps(config))
 class Owned(Transport):
  closed=False
  def preflight(self):pass
  def close(self):self.closed=True
 transport=Owned()
 with patch('report_agent.evaluation.catalog_batch._transport',return_value=transport),patch('report_agent.migration.generation_job.CodexExecClient',side_effect=RuntimeError('runtime construction unavailable')):
  result=generate_report(p,live=True)
 assert transport.closed and result['report_delivered'] and not result['model_attempted']
 assert not result['all_business_data_implemented']
 with patch('report_agent.migration.generation_job.CodexExecClient') as model:
  assert generate_report(p,live=True,resume=True)==result
 model.assert_not_called()

def test_explicit_measured_feedback_selection_is_not_lost_to_old_keyword_ranking(job):
 root,_=job;inventory=[{'TABLE_SCHEMA':'dbo','TABLE_NAME':'zxq','TABLE_TYPE':'BASE TABLE'}]
 (root/'inventory.json').write_text(json.dumps({'rows':inventory}));p=root/'job.json';config=json.loads(p.read_text());config['evidence_feedback']['inventory_sha256']=hashlib.sha256((root/'inventory.json').read_bytes()).hexdigest();p.write_text(json.dumps(config))
 class SelectedClient(Client):
  def invoke(self,*args):
   reply=super().invoke(*args);reply.data['tables']=['dbo.zxq'];return reply
 class SelectedTransport(Transport):
  def fetch(self,sql,limit):
   self.calls.append((sql,limit));return [{'TABLE_SCHEMA':'dbo','TABLE_NAME':'zxq','COLUMN_NAME':'val','DATA_TYPE':'varchar','ORDINAL_POSITION':1}]
 first=result('SELECT TOP 10 code AS code FROM dbo.new_items',7,('Missing relationship evidence for join mapping',))
 second=result('SELECT TOP 10 val AS code FROM dbo.zxq',11)
 with patch('report_agent.migration.generation_job.CodexExecClient',return_value=SelectedClient()),patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
  factory.return_value.build.return_value.run.side_effect=[first,second]
  receipt=generate_report(p,live=True,evidence_transport=SelectedTransport(),evidence_inventory=inventory)
 assert factory.call_count==2 and b'dbo.zxq' in Path(receipt['delivery_file']).read_bytes()
