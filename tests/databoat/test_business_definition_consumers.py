"""Synthetic protocol fixtures; no enterprise feedback or model is invoked."""
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from core.semantics import KnowledgeStore
from report_agent.knowledge.lifecycle import capture_feedback
from report_agent.requirements.contracts import artifact_hash
from report_agent.review.archive import archive_records
from report_agent.review.feedback_workset import prepare_workset


@pytest.fixture
def definition_case(tmp_path):
    store=KnowledgeStore(tmp_path/'shared.sqlite')
    payload=dict(audience='finance',reviewer='Fixture reviewer',overall='pending',
                 notes='Periods follow calendar months.',question_id='period',
                 question_revision='c'*64,supplemental_answers={},scope='Original billing report')
    archive=archive_records(tmp_path/'archive','billing-domain','Fixture report','company-reviews','reviews',
        [dict(id=1,payload=json.dumps(payload),candidate='reviewed',cpt_sha256='b'*64)])
    prepare_workset(archive['directory'],tmp_path/'work','a'*64,'b'*64)
    observation=capture_feedback(store,tmp_path/'work/resolution.json')[0]
    context=dict(report_ids=['billing-domain'],terms=['calendar periods'],on_date='2026-11-26',
                 scope=['definition:calendar-periods'])
    bundle=dict(format='databoat.confirmed-definitions.v1',authorization=dict(
        kind='owner_authorized_existing_confirmation',reference='fixture-owner-request',
        request_sha256='d'*64,curator='Fixture operator'),decisions=[dict(
        confirmation='explicit_instruction',rule=dict(entry_id='billing-calendar',term='calendar periods',
            aliases=['calendar month'],kind='term',concept_id='billing.calendar',domain='billing',
            report_ids=['billing-domain'],scope=['definition:calendar-periods'],valid_from='2020-01-01',
            content={'statement':'Periods follow calendar months.'},
            technical_binding={'status':'pending','physical_refs':[]}),evidence=[dict(
                observation_sha256=observation['sha256'],report_id='billing-domain',
                candidate_sha256=observation['candidate_sha256'],question_id='period',
                question_revision='c'*64,excerpts=['Periods follow calendar months.'])])])
    return store,bundle,context


def test_adoption_cli_prepare_does_not_mutate_or_print_private_definition(definition_case,tmp_path):
    store,bundle,_=definition_case
    job=tmp_path/'adoption.json';job.write_text(json.dumps(bundle),encoding='utf8')
    before=Path(store.path).read_bytes()
    run=subprocess.run([sys.executable,'-m','core.semantics','--db',store.path,'adopt-confirmed',
                        '--bundle',str(job)],capture_output=True,text=True)
    assert run.returncode==0,run.stderr
    result=json.loads(run.stdout)
    assert result['applied'] is False and result['added']==1
    assert Path(store.path).read_bytes()==before
    assert 'Periods follow' not in run.stdout and 'Fixture reviewer' not in run.stdout


def test_applied_definition_is_counted_separately_and_reimport_is_zero(definition_case,tmp_path):
    store,bundle,_=definition_case
    job=tmp_path/'adoption.json';job.write_text(json.dumps(bundle),encoding='utf8')
    args=[sys.executable,'-m','core.semantics','--db',store.path,'adopt-confirmed','--bundle',str(job),'--apply']
    first=subprocess.run(args,capture_output=True,text=True)
    assert first.returncode==0,first.stderr
    second=subprocess.run(args,capture_output=True,text=True)
    assert second.returncode==0,second.stderr
    assert json.loads(first.stdout)['added']==1 and json.loads(second.stdout)['added']==0
    from core.semantics.archive import repository_stats
    stats=repository_stats(store.path)
    assert stats['observation_count']==1 and stats['entry_version_count']==0
    assert stats['business_definition_version_count']==1
    assert stats['business_definition_states']=={'approved':1}


def test_business_definition_reaches_migration_guide_without_fake_physical_binding(definition_case):
    store,bundle,context=definition_case
    from core.semantics.definitions import BusinessDefinitionRepository
    BusinessDefinitionRepository(store.path).adopt(bundle,apply=True)
    from report_agent.knowledge.migration import retrieve_migration_knowledge
    request=dict(database=store.path,terms=['calendar periods'],source_id='fixture-u9',organization='DEMO',
                 schema_sha256='a'*64,on_date='2026-11-26',scope=['field:date'],business_context=context)
    result=retrieve_migration_knowledge(request,'new-billing-task')
    assert result['entries']==[]
    assert len(result['business_definitions'])==1 and len(result['guides'])==1
    guide=result['guides'][0]
    assert 'Periods follow calendar months.' in guide['instruction']
    assert 'Fixture reviewer' not in guide['instruction']
    assert 'request_sha256' not in guide['instruction']
    assert guide['human_approved'] is False
    assert result['business_definitions'][0]['technical_binding']['status']=='pending'


def test_html_business_context_is_bound_without_reapproving_physical_fields(definition_case):
    store,bundle,context=definition_case
    from core.semantics.definitions import BusinessDefinitionRepository
    BusinessDefinitionRepository(store.path).adopt(bundle,apply=True)
    from core.semantics.consumer_definitions import attach_business_knowledge
    requirement=dict(report_id='new-billing-task',revision_id='r1',fields=[dict(id='date',label='calendar periods')])
    candidate=dict(report_id=requirement['report_id'],revision_id='r1',requirement_sha256=artifact_hash(requirement),
                   fields=[],selected_fields={'date':'schema:u9:column:dbo.Invoice.Date'},semantic_status='pending')
    candidate['sha256']=artifact_hash(candidate)
    result=attach_business_knowledge(candidate,requirement,store.path,context)
    assert result['selected_fields']==candidate['selected_fields']
    assert result['semantic_status']=='pending'
    assert result['business_knowledge_context']==context
    assert len(result['business_knowledge'])==1
    from report_agent.requirements.generation import _candidate_view
    visible=_candidate_view(result)
    assert visible['business_knowledge'][0]['content']['statement']=='Periods follow calendar months.'
    assert 'Fixture reviewer' not in json.dumps(visible)
    assert result['sha256']==artifact_hash(result)


def test_shared_qa_knowledge_lookup_returns_definition_not_physical_rule(definition_case):
    store,bundle,context=definition_case
    from core.semantics.definitions import BusinessDefinitionRepository
    BusinessDefinitionRepository(store.path).adopt(bundle,apply=True)
    from core.semantics.consumer_definitions import retrieve_business_knowledge
    result=retrieve_business_knowledge(store.path,context)
    assert result['entries'][0]['status']=='approved'
    assert result['entries'][0]['technical_binding']['physical_refs']==[]
    assert result['receipt']['stage']=='retrieved'
    with sqlite3.connect(store.path) as db:
        assert db.execute('SELECT count(*) FROM confirmed_knowledge').fetchone()[0]==0


def test_html_frozen_definition_cannot_be_sent_again_after_revocation(definition_case):
    store,bundle,context=definition_case
    from core.semantics.definitions import BusinessDefinitionRepository
    repository=BusinessDefinitionRepository(store.path)
    saved=repository.adopt(bundle,apply=True)['entries'][0]
    from core.semantics.consumer_definitions import attach_business_knowledge
    requirement=dict(report_id='new-task',revision_id='r1',fields=[])
    candidate=dict(report_id='new-task',revision_id='r1',requirement_sha256=artifact_hash(requirement),fields=[])
    candidate['sha256']=artifact_hash(candidate)
    attached=attach_business_knowledge(candidate,requirement,store.path,context)
    repository.revoke(saved['entry_id'],reason='Fixture withdrawal',authorization=bundle['authorization'],expected_sha256=saved['sha256'])
    from report_agent.requirements.generation import _candidate_view
    with pytest.raises(ValueError,match='definition.*changed|definition.*current'):
        _candidate_view(attached)


def test_migration_guard_rejection_happens_before_any_client_call(tmp_path):
    from report_agent.migration.generation_job import _RecordedClient
    calls=[]
    class Client:
        config=None
        def invoke(self,*args):
            calls.append(args)
            raise AssertionError('A revoked definition reached the client')
    def guard():
        raise ValueError('Definition snapshot changed')
    from report_agent.agents.base import DeterministicHardFailure
    client=_RecordedClient(Client(),tmp_path/'calls',semantic_guard=guard)
    with pytest.raises(DeterministicHardFailure,match='definition'):
        client.invoke('monolithic','fixture',{}, {})
    assert calls==[]


def test_migration_business_conflict_is_explicit_machine_context_not_human_approval(definition_case):
    from copy import deepcopy
    store,bundle,context=definition_case
    from core.semantics.definitions import BusinessDefinitionRepository
    changed=deepcopy(bundle['decisions'][0]);changed['rule']['entry_id']='conflicting-calendar'
    changed['rule']['content']['statement']='A conflicting fixture interpretation'
    bundle['decisions'].append(changed)
    BusinessDefinitionRepository(store.path).adopt(bundle,apply=True)
    from report_agent.knowledge.migration import retrieve_migration_knowledge
    request=dict(database=store.path,terms=['calendar periods'],source_id='fixture-u9',organization='DEMO',
                 schema_sha256='a'*64,on_date='2026-11-26',scope=['field:date'],business_context=context)
    result=retrieve_migration_knowledge(request,'new-billing-task')
    assert len(result['business_conflicts'])==1 and result['business_definitions']==[]
    from report_agent.skills import skill_context
    experience=skill_context('monolithic',{'report_id':'new-billing-task','human_guides':result['guides']})
    warnings=[guide for guide in experience['human_guides'] if guide['status']=='semantic_conflict']
    assert len(warnings)==1 and warnings[0]['human_approved'] is False
    assert 'conflicting-calendar' in warnings[0]['instruction']


@pytest.mark.parametrize('key',['term','scope'])
def test_public_identity_and_scope_cannot_expose_private_paths(key):
    from core.semantics.validation import fingerprint
    entry=dict(entry_id='fixture-rule',version=1,term='fixture',kind='term',status='approved',
               scope=['field:date'],content={'statement':'A scoped definition'})
    entry[key]=['C:\\private\\original.json'] if key=='scope' else 'See(C:\\private\\original.json)'
    entry['sha256']=fingerprint(entry)
    from core.semantics.projection import project_entries
    with pytest.raises(ValueError,match='Private filesystem path'):
        project_entries([entry])
