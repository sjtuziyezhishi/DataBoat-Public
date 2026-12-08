from copy import deepcopy
import pytest
from report_agent.orchestration.codex_factory import CodexAgentContext
from report_agent.evidence.models import CandidateEvidenceSet, EvidencePack


@pytest.mark.parametrize('mode',['expert','planner_direct'])
@pytest.mark.parametrize('role',['planner','worker','monolithic','reviewer','data_expert'])
def test_generation_roles_only_receive_verified_visible_observations(mode,role):
    refs=('schema:u9:table:dbo.AR','schema:u9:column:dbo.AR.ID')
    candidates=CandidateEvidenceSet('r','schema','corpus',refs,(),(),(),10)
    pack=(EvidencePack.for_planner_direct(candidates) if mode=='planner_direct' else
          EvidencePack.from_expert(candidates,selected_schema_refs=refs,selected_mapping_refs=(),selected_skill_refs=(),unresolved_questions=(),evidence_refs=refs))
    valid={'observation_id':'verified','origin':'readonly-probe','collected_at':'2026-10-31','scope':'one bounded query',
           'query_sha256':'a'*64,'metrics':{'measurement':'repeated physical entity keys observed'},'schema_refs':[refs[1]]}
    guessed={**valid,'observation_id':'guess','origin':'model-guess'}
    undated={**valid,'observation_id':'undated','collected_at':''}
    invisible={**valid,'observation_id':'invisible','schema_refs':['schema:u9:column:dbo.Other.ID']}
    packet={'source_catalog_hash':'catalog','source_bundle_hash':'bundle','observations':[valid,guessed,undated,invisible]}
    before=deepcopy(packet)
    context=CodexAgentContext('r','migration','U9',evidence_pack=pack,evidence={
        'record_catalog':{ref:{'ref_id':ref} for ref in refs},'runtime_observations':packet})
    view=context.to_dict(role)['evidence']['runtime_observations']
    assert [x['observation_id'] for x in view['observations']]==['verified']
    assert packet==before


def test_unbound_observations_stay_with_manager_without_blocking_generation():
    packet={'observations':[{'observation_id':'unbound','schema_refs':[]}]}
    context=CodexAgentContext('r','migration','U9',evidence={'runtime_observations':packet})
    assert context.to_dict('planner')['evidence']['runtime_observations']['observations']==[]
    assert len(packet['observations'])==1
    assert 'runtime_observations' not in context.to_dict('supervisor')['evidence']
