import json
from report_agent.requirements.contracts import artifact_hash


def test_one_explicit_prepare_retry_archives_failed_pure_model_attempt(tmp_path):
 from report_agent.portal.recovery import retry_recommendation
 c={'fields':[]};c['sha256']=artifact_hash(c)
 attempt=tmp_path/('recommendation-'+c['sha256']+'.attempt.json')
 attempt.write_text(json.dumps({'state':'unknown','error_type':'RetryableGenerationError'}))
 result=retry_recommendation(c,tmp_path)
 assert result['sha256']!=c['sha256'] and result['recommendation_retry']==1
 assert attempt.exists() and (tmp_path/'candidate-history'/(c['sha256']+'.json')).exists()
 attempt2=tmp_path/('recommendation-'+result['sha256']+'.attempt.json');attempt2.write_text(attempt.read_text())
 assert retry_recommendation(result,tmp_path) is None


def test_in_progress_or_hard_failure_is_not_replayed(tmp_path):
 from report_agent.portal.recovery import retry_recommendation
 c={'fields':[]};c['sha256']=artifact_hash(c);f=tmp_path/('recommendation-'+c['sha256']+'.attempt.json')
 for value in [{'state':'started'},{'state':'rejected','error_type':'ValueError'},{'state':'unknown','error_type':'DeterministicHardFailure'}]:
  f.write_text(json.dumps(value));assert retry_recommendation(c,tmp_path) is None
