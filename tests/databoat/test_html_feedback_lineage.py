"""Revision feedback survives generation inputs; no database or model access."""
from copy import deepcopy
import json
import sqlite3
from pathlib import Path

import pytest

from report_agent.portal.core import Portal
from report_agent.requirements.contracts import artifact_hash


class _Reply:
    def __init__(self, row=None):
        self.row = row

    def fetchone(self):
        return self.row


class _MemoryTasks:
    """Only Portal.create's task transaction; never opens a SQLite connection."""
    def __init__(self, rows):
        self.rows = rows

    def get(self, key):
        return self.rows[key]

    def connect(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, args=()):
        if sql == 'BEGIN IMMEDIATE' or sql.startswith('SELECT id,request_hash'):
            return _Reply()
        if sql.startswith('SELECT COUNT(*)'):
            return _Reply((len(self.rows),))
        if sql.startswith('SELECT COALESCE(MAX(revision)'):
            return _Reply((max(t['revision'] for t in self.rows.values()
                               if t['report_id'] == args[0])+1,))
        if sql.startswith('INSERT INTO tasks'):
            task_id, report_id, revision, data, status, *_ = args
            self.rows[task_id] = dict(id=task_id, report_id=report_id, revision=revision,
                                     data=json.loads(data), status=status)
            return _Reply()
        raise AssertionError('Unexpected task operation: '+sql)


@pytest.fixture
def revision_portal(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('No database access in revision feedback tests')
    monkeypatch.setattr(sqlite3, 'connect', forbidden)
    runtime = tmp_path/'runtime.json'
    index = tmp_path/'index.json'
    runtime.write_text('{}', encoding='utf8')
    index.write_text('{}', encoding='utf8')
    parent = dict(id='a'*32, report_id='html-synthetic', revision=1,
                  data={'profile_id':'registered'}, status='html_ready')
    portal = Portal.__new__(Portal)
    portal.root = tmp_path
    portal.config = dict(workflow_mode='excel_it', profiles={'registered':dict(
        organization='SYNTHETIC', runtime=str(runtime), index=str(index))})
    portal.store = _MemoryTasks({parent['id']:parent})
    details = {parent['id']:dict(candidate={'sha256':'b'*64}, bundle_sha256='c'*64,
        confirmation={'answers':[]}, final_reviews=[], warning_answers=[], submissions=[],
        requirement={'guidance':[], 'unknowns':[]})}
    portal.detail = lambda task_id, role: details[task_id]
    portal.summary = lambda task: {k:task[k] for k in ('id','report_id','revision')}
    return portal, parent, details


def _answer():
    return dict(report_id='html-synthetic', revision_id='r1', requirement_sha256='f'*64,
        candidate_sha256='b'*64, question_id='field-amount-it', question_revision=7,
        role='it', reviewer='Synthetic person', decision='accepted',
        notes='SYNTHETIC: amount is restricted to calendar 2025 only.',
        scope=['field:amount'], selection={'field_id':'amount',
            'ref_id':'schema:u9:column:dbo.Invoice.Amount'}, sha256='1'*64)


def _child(portal, parent, key, **changes):
    body = dict(profile_id='registered', title='Synthetic', grain='明细记录',
        fields=[dict(id='amount', label='金额', meaning='amount')],
        parent_id=parent['id'], idempotency_key=key)
    task = portal.create({**body, **changes}, 'synthetic-member')
    directory = Path(portal.store.get(task['id'])['data']['directory'])
    return task, directory, json.loads((directory/'requirement.json').read_text(encoding='utf8'))


def test_next_revision_keeps_original_answer_binding_in_generation_guidance(revision_portal):
    portal, parent, details = revision_portal
    answer = _answer()
    details[parent['id']]['confirmation']['answers'] = [answer]
    before = deepcopy(details[parent['id']])
    _, directory, requirement = _child(portal, parent, 'r2')
    guidance = json.loads(requirement['guidance'][0])
    forwarded = guidance['previous_revision_feedback'][0]
    for key in ('report_id','revision_id','requirement_sha256','candidate_sha256',
                'question_id','question_revision','scope','selection','decision','notes','role','sha256'):
        assert forwarded.get(key) == answer[key], key+' lost from actual planning context'
    assert 'reviewer' not in forwarded
    assert guidance['automatic_approval'] is False
    snapshot = json.loads((directory/'previous-feedback.json').read_text(encoding='utf8'))
    assert snapshot['candidate_answers'] == [answer]
    assert snapshot['automatic_approval'] is False
    job = json.loads((directory/'job.json').read_text(encoding='utf8'))
    assert not Path(job['confirmation_db']).exists(), 'Approval must remain revision-local'
    assert details[parent['id']] == before


@pytest.mark.parametrize('mode,context_field', [('excel_it','guidance'), ('legacy','unknowns')])
def test_third_revision_retains_earlier_scope_in_actual_planner_payload(revision_portal, mode, context_field):
    from report_agent.requirements.generation import propose_query_contract

    portal, parent, details = revision_portal
    if mode == 'legacy':
        portal.config.pop('workflow_mode')
    details[parent['id']]['confirmation']['answers'] = [_answer()]
    details[parent['id']]['requirement'][context_field] = ['SYNTHETIC: preserve detail grain.']
    child, child_directory, second = _child(portal, parent, 'r2')
    frozen_second = (child_directory/'previous-feedback.json').read_bytes()
    details[child['id']] = dict(candidate={'sha256':'d'*64}, bundle_sha256='e'*64,
        confirmation={'answers':[]}, final_reviews=[], warning_answers=[], submissions=[], requirement=second)
    _, directory, third = _child(portal, child, 'r3', notes='SYNTHETIC: rename the report title.')
    assert all(item in third[context_field] for item in second[context_field])
    assert 'calendar 2025' in json.dumps(third[context_field])
    assert 'preserve detail grain' in json.dumps(third[context_field])
    assert (child_directory/'previous-feedback.json').read_bytes() == frozen_second
    assert not Path(json.loads((directory/'job.json').read_text(encoding='utf8'))['confirmation_db']).exists()

    candidate = dict(report_id=third['report_id'], revision_id=third['revision_id'],
        requirement_sha256=artifact_hash(third), fields=[])
    candidate['sha256'] = artifact_hash(candidate)
    registry = dict(source_id='synthetic', database='warehouse', resources=[dict(
        database='warehouse', schema='dbo', table='Invoice', source_sha256='9'*64,
        provenance='synthetic complete metadata', columns=[{'name':'Amount','type':'decimal'}])])
    class Captured(Exception):
        pass
    class Capture:
        def invoke(self, stage, instructions, payload, schema):
            self.payload = payload
            raise Captured()
    client = Capture()
    with pytest.raises(Captured):
        propose_query_contract(third, candidate, registry, client)
    assert client.payload['requirement'] == third
    assert 'calendar 2025' in json.dumps(client.payload['requirement'])


def test_final_review_guidance_preserves_its_candidate_bundle_and_delivery_scope(revision_portal):
    portal, parent, details = revision_portal
    review = dict(role='finance', reviewer='Synthetic person', decision='rejected',
        notes='SYNTHETIC: sampled amounts need correction.', candidate_sha256='b'*64,
        bundle_sha256='c'*64, delivery_scope='partial', sha256='2'*64)
    details[parent['id']]['final_reviews'] = [review]
    _, _, requirement = _child(portal, parent, 'r2')
    forwarded = json.loads(requirement['guidance'][0])['previous_revision_feedback'][0]
    for key in ('candidate_sha256','bundle_sha256','delivery_scope','sha256'):
        assert forwarded.get(key) == review[key]
    assert 'reviewer' not in forwarded


def test_inherited_guidance_budget_refuses_instead_of_silently_dropping_notes(revision_portal):
    portal, parent, details = revision_portal
    details[parent['id']]['requirement']['guidance'] = ['SYNTHETIC: '+'x'*64000]
    with pytest.raises(ValueError, match='历史反馈.*预算'):
        _child(portal, parent, 'r2')


@pytest.mark.parametrize('mode', ['excel_it','legacy'])
def test_revision_keeps_both_parent_context_channels_without_reclassifying_unknowns(revision_portal, mode):
    portal, parent, details = revision_portal
    if mode == 'legacy':
        portal.config.pop('workflow_mode')
    original = {'guidance':['SYNTHETIC: preserve the calendar 2025 scope.'],
                'unknowns':['SYNTHETIC: shipment date mapping remains unresolved.']}
    details[parent['id']]['requirement'] = deepcopy(original)
    _, directory, requirement = _child(portal, parent, 'r2')
    assert requirement['guidance'] == original['guidance']
    assert requirement['unknowns'] == original['unknowns']
    snapshot = json.loads((directory/'previous-feedback.json').read_text(encoding='utf8'))
    assert snapshot['inherited_guidance'] == original['guidance']
    assert snapshot['inherited_unknowns'] == original['unknowns']
