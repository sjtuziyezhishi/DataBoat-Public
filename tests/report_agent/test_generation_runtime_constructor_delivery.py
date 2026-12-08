"""Recoverable runtime initialization is technical pending, not lost delivery."""
import hashlib,importlib.util,json,sys
from pathlib import Path
from unittest.mock import patch
import pytest
from report_agent.migration.generation_job import generate_report
from report_agent.agents.base import DeterministicHardFailure

spec=importlib.util.spec_from_file_location('runtime_constructor_fixture',Path(__file__).with_name('test_generation_evidence_feedback_integration.py'))
f=importlib.util.module_from_spec(spec);sys.modules[spec.name]=f;spec.loader.exec_module(f);job=f.job


@pytest.mark.parametrize('error',[RuntimeError('SYNTHETIC-private-runtime-detail'),OSError('synthetic unavailable'),ImportError('synthetic dependency unavailable')])
def test_recoverable_runtime_constructor_failure_delivers_original_template_with_zero_calls(job,error):
 root,_=job;source=(root/'source.cpt').read_bytes()
 with patch('report_agent.migration.generation_job.CodexExecClient',side_effect=error),patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
  result=generate_report(root/'job.json',live=True)
 factory.assert_not_called();assert result['report_delivered'] and not result['candidate_generated']
 assert b'<Report name="page"' in Path(result['delivery_file']).read_bytes() and (root/'source.cpt').read_bytes()==source
 assert result['generation_tokens']==0 and result['usage_complete'] and not result['model_attempted'] and not result['codex_invoked']
 assert not result['all_business_data_implemented'] and not result['human_approved']
 assert any(x['kind']=='generation_runtime_unavailable' and x['owner']=='framework_manager' and not x['requires_company_answer'] for x in result['technical_tasks'])
 assert 'SYNTHETIC-private-runtime-detail' not in json.dumps(result)


@pytest.mark.parametrize('retained',['generated','safe_rejected_sql'])
def test_runtime_unavailable_preserves_independently_source_bound_valid_sql(job,monkeypatch,retained):
 root,_=job;import report_agent.migration.generation_job as module;real=module.CheckpointStore
 sql='SELECT TOP 10 code AS code FROM dbo.new_items';refs=['schema:u9:table:dbo.new_items','schema:u9:column:dbo.new_items.code']
 def existing(*a,**kw):
  store=real(*a,**kw);row={'state':'generated' if retained=='generated' else 'failed','name':'detail','schema_refs':refs,'usage_complete':True,'generation_tokens':0}
  row['sql' if retained=='generated' else 'safe_rejected_sql']=sql;store.record('dataset-001',row);return store
 monkeypatch.setattr(module,'CheckpointStore',existing)
 with patch('report_agent.migration.generation_job.CodexExecClient',side_effect=RuntimeError('unavailable')):result=generate_report(root/'job.json',live=True)
 assert b'dbo.new_items' in Path(result['delivery_file']).read_bytes()
 assert not result['all_business_data_implemented'] and not result['human_approved']


def test_terminal_runtime_failure_resume_is_file_only(job):
 root,_=job
 with patch('report_agent.migration.generation_job.CodexExecClient',side_effect=RuntimeError('unavailable')):first=generate_report(root/'job.json',live=True)
 with patch('report_agent.migration.generation_job.CodexExecClient') as model,patch('report_agent.evaluation.catalog_batch._transport') as transport:
  assert generate_report(root/'job.json',live=True,resume=True)==first
 model.assert_not_called();transport.assert_not_called()


@pytest.mark.parametrize('error',[ValueError('explicit runtime configuration mismatch'),DeterministicHardFailure('explicit deterministic policy conflict')])
def test_explicit_runtime_config_or_policy_conflict_stays_hard(job,error):
 root,_=job
 with patch('report_agent.migration.generation_job.CodexExecClient',side_effect=error):
  with pytest.raises(type(error)):generate_report(root/'job.json',live=True)
 assert not list((root/'run').glob('**/delivery.cpt'))


def test_source_fingerprint_conflict_rejected_before_runtime_constructor(job):
 root,_=job;p=root/'job.json';j=json.loads(p.read_text());j['source_sha256']='0'*64;p.write_text(json.dumps(j))
 with patch('report_agent.migration.generation_job.CodexExecClient') as model:
  with pytest.raises(ValueError,match='fingerprint'):generate_report(p,live=True)
 model.assert_not_called()


def test_invalid_runtime_reasoning_policy_rejected_before_client_constructor(job):
 root,_=job;p=root/'job.json';j=json.loads(p.read_text());j['reasoning']='not-an-authorized-effort';p.write_text(json.dumps(j))
 with patch('report_agent.migration.generation_job.CodexExecClient') as model:
  with pytest.raises(ValueError,match='reasoning'):generate_report(p,live=True)
 model.assert_not_called();assert not list((root/'run').glob('**/delivery.cpt'))


@pytest.mark.parametrize('known',[True,False])
def test_startup_failure_resume_preserves_all_prior_failed_usage_and_history(job,known):
 from report_agent.agents.base import RetryableGenerationError
 from report_agent.domain.artifacts import ModelUsage
 root,_=job;p=root/'job.json';j=json.loads(p.read_text());j['evidence_feedback']['enabled']=False;p.write_text(json.dumps(j))
 error=RetryableGenerationError('synthetic earlier rejected generation',usage=ModelUsage('monolithic',5,2) if known else None,validation_error='synthetic pending source definition')
 with patch('report_agent.migration.generation_job.CodexExecClient',return_value=f.Client()),patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
  factory.return_value.build.return_value.run.side_effect=error;first=generate_report(p,live=True)
 before=json.loads((root/'run/checkpoint.json').read_text())['items']['dataset-001']
 assert first['generation_tokens']==(7 if known else 0) and first['usage_complete'] is known
 with patch('report_agent.migration.generation_job.CodexExecClient',side_effect=RuntimeError('new startup unavailable')):second=generate_report(p,live=True,resume=True)
 after=json.loads((root/'run/checkpoint.json').read_text())['items']['dataset-001']
 assert after==before and second['generation_tokens']==first['generation_tokens']
 assert second['usage_complete'] is known and second['report_delivered']
 assert any(x['kind']=='generation_runtime_unavailable' for x in second['technical_tasks'])


@pytest.mark.parametrize('known',[False,True])
def test_typed_retryable_startup_preserves_reported_usage_or_unknown_flag(job,known):
 from report_agent.agents.base import RetryableGenerationError
 from report_agent.domain.artifacts import ModelUsage
 root,_=job;error=RetryableGenerationError('typed synthetic startup unavailable',usage=ModelUsage('monolithic',5,2) if known else None)
 with patch('report_agent.migration.generation_job.CodexExecClient',side_effect=error),patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
  result=generate_report(root/'job.json',live=True)
 factory.assert_not_called();assert result['report_delivered'] and not result['model_attempted']
 assert result['generation_tokens']==(7 if known else 0) and result['usage_complete'] is known
 assert result['runtime_initialization_known_tokens']==(7 if known else 0)
 assert result['runtime_initialization_usage_complete'] is known
 assert len(result['runtime_initialization_attempts'])==1


def test_typed_startup_usage_is_aggregated_once_across_multiple_datasets(job):
 from report_agent.agents.base import RetryableGenerationError
 from report_agent.domain.artifacts import ModelUsage
 root,_=job;p=root/'job.json';j=json.loads(p.read_text());src=root/'source.cpt';raw=src.read_bytes();start=raw.index(b'<TableData name="detail"');end=raw.index(b'</TableData>',start)+len(b'</TableData>');copy=raw[start:end].replace(b'name="detail"',b'name="second"');raw=raw.replace(b'</TableDataMap>',copy+b'</TableDataMap>');src.write_bytes(raw);j['source_sha256']=hashlib.sha256(raw).hexdigest();p.write_text(json.dumps(j))
 error=RetryableGenerationError('synthetic startup usage',usage=ModelUsage('monolithic',5,2))
 with patch('report_agent.migration.generation_job.CodexExecClient',side_effect=error):result=generate_report(p,live=True)
 assert result['report_delivered'] and result['sql_dataset_count']==2 and result['generation_tokens']==7
 assert len(result['runtime_initialization_attempts'])==1
 rows=json.loads((root/'run/checkpoint.json').read_text())['items'];assert len(rows)==2 and all(x['generation_tokens']==0 for x in rows.values())


@pytest.mark.parametrize('known',[False,True])
def test_explicit_resume_preserves_startup_usage_journal_exactly_once(job,known):
 from report_agent.agents.base import RetryableGenerationError
 from report_agent.domain.artifacts import ModelUsage
 root,_=job;p=root/'job.json';j=json.loads(p.read_text());j['evidence_feedback']['enabled']=False;p.write_text(json.dumps(j));error=RetryableGenerationError('synthetic startup',usage=ModelUsage('monolithic',5,2) if known else None)
 with patch('report_agent.migration.generation_job.CodexExecClient',side_effect=error):first=generate_report(p,live=True)
 initial=sorted((root/'run/runtime-initialization-attempts').glob('*.json'));assert len(initial)==1;before=initial[0].read_bytes()
 with patch('report_agent.migration.generation_job.CodexExecClient',side_effect=RuntimeError('later startup unavailable')):second=generate_report(p,live=True,resume=True)
 assert initial[0].read_bytes()==before and len(second['runtime_initialization_attempts'])==2
 assert second['generation_tokens']==first['generation_tokens']==(7 if known else 0)
 assert second['usage_complete'] is known


def test_foreign_exception_active_usage_getters_are_never_executed(job):
 root,_=job;calls=[]
 class ForeignRuntimeError(RuntimeError):
  @property
  def usages(self):calls.append('usages');raise RuntimeError('SYNTHETIC-active-getter')
  @property
  def usage(self):calls.append('usage');raise RuntimeError('SYNTHETIC-active-getter')
  @property
  def usage_complete(self):calls.append('flag');raise RuntimeError('SYNTHETIC-active-getter')
 with patch('report_agent.migration.generation_job.CodexExecClient',side_effect=ForeignRuntimeError('original startup failure')):result=generate_report(root/'job.json',live=True)
 assert result['report_delivered'] and calls==[] and result['usage_complete'] is False
 assert not result['runtime_initialization_usage_complete'] and 'SYNTHETIC-active-getter' not in json.dumps(result)


def test_model_usage_subclass_getter_is_not_executed_or_certified(job):
 from report_agent.agents.base import RetryableGenerationError
 from report_agent.domain.artifacts import ModelUsage
 root,_=job;calls=[]
 class ForeignUsage(ModelUsage):
  @property
  def total_tokens(self):calls.append('tokens');raise RuntimeError('SYNTHETIC-active-usage-getter')
 error=RetryableGenerationError('typed startup',usage=ForeignUsage('monolithic',5,2))
 with patch('report_agent.migration.generation_job.CodexExecClient',side_effect=error):result=generate_report(root/'job.json',live=True)
 assert result['report_delivered'] and calls==[] and not result['usage_complete']
 assert result['runtime_initialization_known_tokens']==0 and not result['runtime_initialization_usage_complete']


def test_malformed_usage_complete_flag_cannot_be_truthy_promoted(job):
 from report_agent.agents.base import RetryableGenerationError
 from report_agent.domain.artifacts import ModelUsage
 root,_=job;error=RetryableGenerationError('typed startup',usage=ModelUsage('monolithic',5,2));error.usage_complete='yes'
 with patch('report_agent.migration.generation_job.CodexExecClient',side_effect=error):result=generate_report(root/'job.json',live=True)
 assert result['report_delivered'] and result['generation_tokens']==7 and not result['usage_complete']
