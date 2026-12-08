import hashlib
import json
import pytest
from report_agent.review.archive import archive_records


def test_workset_preserves_all_originals_excludes_tests_and_requires_manager_interpretation(tmp_path):
    from report_agent.review.feedback_workset import prepare_workset, load_guides
    rows=[{'id':1,'payload':json.dumps({'reviewer':'Finance','question_id':'date','answer':'Use signed date'})},
          {'id':2,'payload':json.dumps({'reviewer':'SYSTEM_TEST','answer':'not a business rule'})}]
    archived=archive_records(tmp_path/'archive','r','Report','company','reviews',rows)
    output=tmp_path/'work';result=prepare_workset(archived['directory'],output,'a'*64,'b'*64)
    assert result['business_records']==1 and result['excluded_system_tests']==1
    ledger=json.loads((output/'resolution.json').read_text(encoding='utf8'))
    assert ledger['entries'][0]['instruction']=='Use signed date'
    assert load_guides(output/'resolution.json')==[]
    ledger['entries'][0]['instruction_confirmed']=True
    (output/'resolution.json').write_text(json.dumps(ledger),encoding='utf8')
    guides=load_guides(output/'resolution.json')
    assert guides[0]['instruction']=='Use signed date' and guides[0]['report_id']=='r'
    from report_agent.orchestration.codex_factory import CodexAgentContext
    from report_agent.agents.codex_stage import CodexStageAgent
    from types import SimpleNamespace
    context=CodexAgentContext('r','migration','U9',feedback_resolution_file=str(output/'resolution.json'))
    class Capture:
        def invoke(self,stage,instructions,payload,schema):
            self.payload=payload
            raise RuntimeError('stop before model')
    client=Capture();agent=CodexStageAgent('worker','test',SimpleNamespace(schema={}),client,context=context.to_dict('worker'))
    with pytest.raises(RuntimeError):agent.run({'task':'test'})
    assert client.payload['context']['experience']['human_guides'][0]['instruction']=='Use signed date'
    assert 'feedback_resolution_file' not in client.payload['context']
    assert context.to_dict('reviewer')['human_guides']==[]
    source=output/ledger['entries'][0]['source']['path'];source.write_text('tampered')
    with pytest.raises(ValueError,match='fingerprint'):load_guides(output/'resolution.json')
    with pytest.raises(ValueError):prepare_workset(archived['directory'],output,'a'*64,'b'*64)


def test_actual_portal_notes_reach_workset_without_becoming_automatic_approval(tmp_path):
    from report_agent.review.feedback_workset import prepare_workset, load_guides
    rows=[{'id':1,'payload':json.dumps({'reviewer':'Finance','question_id':'date','notes':'Use actual customer receipt date; never shipment confirmation'})}]
    archived=archive_records(tmp_path/'archive','r','Report','company','reviews',rows)
    output=tmp_path/'work'
    prepare_workset(archived['directory'],output,'a'*64,'b'*64)
    ledger=json.loads((output/'resolution.json').read_text(encoding='utf8'))
    assert ledger['entries'][0]['instruction']=='Use actual customer receipt date; never shipment confirmation'
    assert ledger['entries'][0]['status']=='engineering_pending'
    assert ledger['entries'][0]['instruction_confirmed'] is False
    assert load_guides(output/'resolution.json')==[]
