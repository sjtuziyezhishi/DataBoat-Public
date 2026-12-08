"""Synthetic business definitions cannot disappear into lineage/cache shortcuts."""
from copy import deepcopy
import json

import pytest

from core.semantics.validation import fingerprint
from report_agent.portal.resolution import resolve_saved_selection
from report_agent.requirements.contracts import artifact_hash
from report_agent.requirements.generation import _candidate_view
from report_agent.requirements.selected_projection import projection_guidance_context,resolve_projection
from tests.report_agent.test_selected_projection import inputs
from tests.report_agent.test_selected_projection_guidance import resolution_inputs,persisted_resolution


def definition():
    value=dict(entry_id='business.demo.date',version=1,term='posting date',kind='term',
        scope=['definition:posting-date'],status='approved',aliases=['date'],concept_id='demo.date',
        content={'statement':'Use posting date for calendar periods'},
        technical_binding={'status':'pending','physical_refs':[]},
        evidence={'original':'C:\\private\\answer.json','reviewer':'PRIVATE_REVIEWER'})
    return {**value,'sha256':fingerprint(value)}


def conflict():
    return dict(term='date',kind='term',scope='definition:posting-date',concept_id='demo.date',
        entry_ids=['business.demo.date','business.demo.other'],reviewer='PRIVATE_REVIEWER',
        raw_feedback_refs=['C:\\private\\answer.json'])


def bind(candidate,*,conflicted=False):
    frozen=deepcopy(candidate)
    frozen.update(business_knowledge=[] if conflicted else [definition()],
        business_knowledge_context={'report_ids':['date-domain'],'terms':['posting date'],
            'on_date':'2026-11-26','scope':['definition:posting-date']},
        business_knowledge_conflicts=[conflict()] if conflicted else [],
        business_knowledge_snapshot_sha256='a'*64)
    frozen['sha256']=artifact_hash(frozen)
    return frozen


@pytest.mark.parametrize('conflicted',[False,True])
def test_applicable_business_definition_or_conflict_defers_to_existing_planner(conflicted):
    requirement,candidate,runtime,definitions=inputs()
    bound=bind(candidate,conflicted=conflicted);before=deepcopy(bound)
    assert resolve_projection(requirement,bound,runtime,definitions) is None
    assert bound==before


@pytest.mark.parametrize('change',['version','content','withdrawal','context','conflicts','snapshot'])
def test_business_semantic_dependencies_change_guidance_fingerprint(change):
    requirement,candidate,_,_=inputs();first=bind(candidate);second=deepcopy(first)
    if change=='version':second['business_knowledge'][0]['version']=2
    elif change=='content':second['business_knowledge'][0]['content']['statement']='Use invoice date'
    elif change=='withdrawal':second['business_knowledge']=[]
    elif change=='context':second['business_knowledge_context']['on_date']='2026-11-27'
    elif change=='conflicts':second['business_knowledge_conflicts']=[conflict()]
    else:second['business_knowledge_snapshot_sha256']='b'*64
    assert artifact_hash(projection_guidance_context(requirement,first))!=artifact_hash(projection_guidance_context(requirement,second))


def test_legacy_guidance_shape_and_fingerprint_are_unchanged_without_business_metadata():
    requirement,candidate,runtime,definitions=inputs()
    expected=dict(requirement_sha256=artifact_hash(requirement),guidance=[],unknowns=[],selection_guidance=[],
        knowledge=dict(entries=[],conflicts=[],context=None,retrieval_context=None,scope_bindings={}))
    assert projection_guidance_context(requirement,candidate)==expected
    candidate.update(business_knowledge=[],business_knowledge_context=None,
        business_knowledge_conflicts=[],business_knowledge_snapshot_sha256=None)
    assert projection_guidance_context(requirement,candidate)==expected
    assert resolve_projection(requirement,candidate,runtime,definitions)


def test_business_use_receipts_are_accounting_and_do_not_invalidate_cache():
    requirement,candidate,_,_=inputs();first=bind(candidate);second=deepcopy(first)
    second['business_knowledge_use_receipt']={'sha256':'c'*64,'stage':'retrieved'}
    assert projection_guidance_context(requirement,first)==projection_guidance_context(requirement,second)


@pytest.mark.parametrize('conflicted',[False,True])
def test_even_matching_cached_lineage_proof_cannot_bypass_business_planning(resolution_inputs,conflicted):
    requirement,candidate,job,root,calls=resolution_inputs
    saved=bind(persisted_resolution(resolution_inputs),conflicted=conflicted)
    # A historical proof may have a matching digest but still have bypassed the
    # business Planner. Never grant that shortcut to an applicable definition.
    saved['execution_resolution']['guidance_sha256']=artifact_hash(projection_guidance_context(requirement,saved))
    saved['sha256']=artifact_hash(saved)
    (root/'candidate.json').write_text(json.dumps(saved),encoding='utf8');before=deepcopy(saved)
    assert resolve_saved_selection(job,requirement,saved,root,root) is False
    current=json.loads((root/'candidate.json').read_text(encoding='utf8'))
    assert 'query_contract' not in current and 'execution_resolution' not in current
    assert current['selected_fields']==before['selected_fields']
    assert current['business_knowledge']==before['business_knowledge']
    assert current['business_knowledge_conflicts']==before['business_knowledge_conflicts']
    assert (root/'candidate-history'/(before['sha256']+'.json')).exists()
    assert len(calls)==(1 if conflicted else 2)
    assert saved==before


@pytest.mark.parametrize('change',['context','snapshot'])
def test_changed_business_context_or_snapshot_invalidates_prior_cached_proof(resolution_inputs,change):
    requirement,candidate,job,root,calls=resolution_inputs
    saved=persisted_resolution(resolution_inputs)
    # No applicable entry is needed: a new empty scoped read is still a changed
    # semantic dependency, and must not retain the previous proof fingerprint.
    saved['business_knowledge']=[];saved['business_knowledge_conflicts']=[]
    if change=='context':saved['business_knowledge_context']={'report_ids':['date-domain']}
    else:saved['business_knowledge_snapshot_sha256']='e'*64
    saved['sha256']=artifact_hash(saved)
    (root/'candidate.json').write_text(json.dumps(saved),encoding='utf8')
    old=deepcopy(saved['execution_resolution'])
    assert resolve_saved_selection(job,requirement,saved,root,root)
    assert len(calls)==2
    current=json.loads((root/'candidate.json').read_text(encoding='utf8'))
    proposal=json.loads((root/('planning-'+current['sha256']+'.json')).read_text(encoding='utf8'))
    assert proposal['execution_resolution']['guidance_sha256']!=old['guidance_sha256']
    assert len(calls)==2


def test_business_conflict_reaches_planner_as_safe_unresolved_content():
    requirement,candidate,_,_=inputs();bound=bind(candidate,conflicted=True)
    # Pure conflict projection, without claiming a repository-bound retrieval.
    # Actual attachment/current-version/revocation gates have separate tests.
    bound.pop('business_knowledge_context')
    public=_candidate_view(bound)
    assert public.get('business_knowledge_conflicts')==[{
        key:conflict()[key] for key in ('term','kind','scope','concept_id','entry_ids')}]
    assert 'PRIVATE_' not in json.dumps(public) and 'private' not in json.dumps(public)


def test_business_conflict_stays_pending_when_planner_omits_it(resolution_inputs):
    from report_agent.requirements.generation import compile_query_contract
    requirement,candidate,job,root,calls=resolution_inputs
    runtime=json.loads((root/'runtime.json').read_text(encoding='utf8'))
    plain=resolve_projection(requirement,candidate,runtime,inputs()[3])
    bound=bind(candidate,conflicted=True)
    result=compile_query_contract(requirement,bound,runtime,plain['plan'],resolved_columns=plain['resolved_fields'])
    assert any('business' in item.lower() and 'date' in item for item in result['pending'])
    assert result['knowledge_usage']['business_definition_conflicts']
