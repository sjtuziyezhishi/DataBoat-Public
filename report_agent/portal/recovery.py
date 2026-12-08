"""Bounded recovery on an explicit prepare request, never replay a running turn."""
import json
from pathlib import Path
from report_agent.requirements.contracts import artifact_hash
from report_agent.requirements.workflow import _write


def retry_recommendation(candidate,root):
    if candidate.get('field_recommendation') or candidate.get('selected_fields') or candidate.get('recommendation_retry',0)>=1:return None
    root=Path(root);key=candidate['sha256'];attempt=root/('recommendation-'+key+'.attempt.json')
    if not attempt.exists() or (root/('recommendation-'+key+'.json')).exists():return None
    value=json.loads(attempt.read_text(encoding='utf8'))
    if value.get('state')!='unknown' or value.get('error_type')!='RetryableGenerationError':return None
    _write(root/'candidate-history'/(key+'.json'),candidate)
    result=dict(candidate,recommendation_retry=1,recommendation_retry_origin=key)
    result['sha256']=artifact_hash(result)
    _write(root/'candidate.json',result)
    return result
