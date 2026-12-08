from types import SimpleNamespace as N
import pytest
from report_agent.migration.evidence_revision_run import run_revisions,feedback_policy

def test_feedback_enabled_requires_pinned_inventory_and_bounded_admin_limits():
 for config in [{'enabled':True},{'enabled':True,'max_revisions':3},{'enabled':True,'max_revisions':True},{'enabled':True,'columns':['x']}]:
  with pytest.raises(ValueError):feedback_policy(config)
 assert feedback_policy(None)['max_revisions']==0

def test_safe_attempt_survives_later_failure_and_all_usage_is_accounted():
 states=[];index=N(index_hash='first');nextindex=N(index_hash='second');calls=[]
 def attempt(index,revision):
  calls.append(index.index_hash)
  if revision:raise ValueError('bad later candidate')
  return {'state':'generated','sql':'real SQL','bundle':{},'generation_tokens':7,'generation_usages':[],'usage_complete':True}
 def gap(error=None,**kw):return {'conditions':[{'code':'missing_relation'}]}
 def revise(*args):return N(index=nextindex,changed=True,decision={},pending=[],usages=[{'total_tokens':3}])
 result,_=run_revisions(index,attempt=attempt,revise=revise,max_revisions=1,checkpoint=states.append,gap_decision=gap,recover=lambda *args:None)
 assert result['sql']=='real SQL' and result['generation_tokens']==10
 assert calls==['first','second'] and len(result['evidence_feedback']['attempts'])==2
 assert states[-1]['state']=='terminal' and not result['usage_complete']

def test_no_gap_does_not_spend_feedback_calls():
 result,_=run_revisions(N(index_hash='a'),attempt=lambda *a:{'state':'generated','bundle':{},'generation_tokens':5,'usage_complete':True},revise=lambda *a:pytest.fail('no gap'),max_revisions=2,checkpoint=lambda *a:None,gap_decision=lambda **a:{'conditions':[]},recover=lambda *a:None)
 assert result['generation_tokens']==5

def test_unchanged_feedback_stops_without_repeated_identical_model_generation():
 index=N(index_hash='a');calls=[]
 def attempt(*a):calls.append(1);return {'state':'failed','bundle':{},'generation_tokens':1,'usage_complete':True}
 result,_=run_revisions(index,attempt=attempt,revise=lambda *a:N(index=index,changed=False,decision={},pending=['unknown'],usages=[]),max_revisions=2,checkpoint=lambda *a:None,gap_decision=lambda **a:{'conditions':['missing']},recover=lambda *a:None)
 assert len(calls)==1 and len(result['evidence_feedback']['revisions'])==1

def test_runtime_error_with_single_known_usage_is_counted():
 from report_agent.domain.artifacts import ModelUsage
 class Failure(RuntimeError):
  usage=ModelUsage('model',2,3)
  usage_complete=True
 def fail(*a):raise Failure('failed runtime')
 row,_=run_revisions(N(index_hash='a'),attempt=fail,revise=None,max_revisions=0,checkpoint=lambda *a:None,gap_decision=lambda *a,**k:{'conditions':[]},recover=lambda *a:None)
 assert row['generation_tokens']==5 and row['usage_complete']

def test_unknown_feedback_usage_keeps_overall_usage_incomplete():
 index=N(index_hash='a')
 row,_=run_revisions(index,attempt=lambda *a:{'state':'generated','bundle':{},'generation_tokens':7,'usage_complete':True},revise=lambda *a:N(index=index,changed=False,decision={},pending=[],usages=[],usage_complete=False),max_revisions=1,checkpoint=lambda *a:None,gap_decision=lambda *a,**k:{'conditions':['missing']},recover=lambda *a:None)
 assert row['generation_tokens']==7 and row['usage_complete'] is False

def test_later_contract_incomplete_sql_does_not_displace_prior_complete_query():
 from report_agent.agents.base import RetryableGenerationError
 calls=[];a=N(index_hash='a');b=N(index_hash='b')
 def attempt(index,revision):
  calls.append(revision)
  if revision:raise RetryableGenerationError('partial later artifact')
  return {'state':'generated','sql':'SELECT known_code,known_name FROM physical_items','bundle':{},'generation_tokens':7,'usage_complete':True}
 def recover(*args):return {'safe_rejected_sql':'SELECT known_code FROM physical_items'}
 row,_=run_revisions(a,attempt=attempt,revise=lambda *args:N(index=b,changed=True,decision={},pending=[],usages=[]),max_revisions=1,checkpoint=lambda *a:None,gap_decision=lambda *a,**kw:{'conditions':['unverified_relation']},recover=recover)
 assert row['state']=='generated'
 assert 'known_name' in row['sql'] and not row.get('safe_rejected_sql')
 assert row['evidence_feedback']['retained_prior_safe_attempt']
 assert row['evidence_feedback']['attempts'][1]['result']['safe_rejected_sql']=='SELECT known_code FROM physical_items'
