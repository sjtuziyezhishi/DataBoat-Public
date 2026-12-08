"""Synthetic historical generation roles, with no model calls or enterprise data."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from report_agent.agents.codex_stage import CodexStageAgent
from report_agent.skills import skill_context


def guide(**changes):
    return dict(id='synthetic-review:2',report_id='synthetic-report',
        roles=['worker','feedback_revision','planner','requirement','data_expert'],
        instruction='SYNTHETIC: omit the retired service fee',source_refs=['synthetic-review:2'],
        source_record_sha256='a'*64,status='human_guidance',human_approved=False,**changes)


def test_monolithic_inherits_historical_planner_worker_intent_without_mutating_source():
    original=guide();frozen=deepcopy(original)
    result=skill_context('monolithic',{'report_id':'synthetic-report','human_guides':[original]})
    assert result['human_guides']==[frozen] and original==frozen
    assert result['role_adaptations']==[{'guide_id':original['id'],'declared_roles':original['roles'],
        'effective_role':'monolithic','reason':'monolithic_combines_legacy_planner_worker'}]
    assert result['human_approved'] is False


def test_actual_monolithic_stage_receives_legacy_guide_before_fake_runtime_stop():
    class Capture:
        def invoke(self,stage,instructions,payload,schema):
            self.payload=payload
            raise RuntimeError('Synthetic stop before external model')
    client=Capture()
    agent=CodexStageAgent('monolithic','synthetic',SimpleNamespace(schema={}),client,
        context={'report_id':'synthetic-report','human_guides':[guide()]})
    with pytest.raises(RuntimeError,match='Synthetic stop'):agent.run({'task':'synthetic migration'})
    experience=client.payload['context']['experience']
    assert experience['human_guides'][0]['id']=='synthetic-review:2'
    assert experience['role_adaptations'][0]['effective_role']=='monolithic'


@pytest.mark.parametrize('roles',[['reviewer'],['evaluator'],['worker','reviewer'],['data_expert'],['supervisor']])
def test_legacy_alias_never_broadens_review_only_unknown_or_noncombined_roles(roles):
    value=guide();value['roles']=roles
    assert skill_context('monolithic',{'report_id':'synthetic-report','human_guides':[value]})['human_guides']==[]


def test_verified_scoped_knowledge_keeps_explicit_role_bounds():
    value=guide();value.update(status='verified_scoped_knowledge',roles=['worker'])
    assert skill_context('monolithic',{'report_id':'synthetic-report','human_guides':[value]})['human_guides']==[]


def test_other_report_and_independent_review_remain_isolated():
    assert skill_context('monolithic',{'report_id':'other','human_guides':[guide()]})['human_guides']==[]
    assert skill_context('reviewer',{'report_id':'synthetic-report','human_guides':[guide()]})=={}


def test_legacy_role_adaptation_does_not_hide_invalid_guidance_status():
    value=guide();value['status']='source_template_guidance'
    with pytest.raises(ValueError,match='explicit status'):
        skill_context('monolithic',{'report_id':'synthetic-report','human_guides':[value]})
