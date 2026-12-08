"""Accepted notes survive deterministic shortcuts and their cached contracts."""
from copy import deepcopy
import json

import pytest

from report_agent.portal.resolution import POLICY, resolve_saved_selection
from report_agent.requirements.contracts import artifact_hash
from report_agent.requirements.generation import _candidate_view
from report_agent.requirements.selected_projection import resolve_projection
from tests.report_agent.test_requirements_contracts import valid_requirement
from tests.report_agent.test_selected_projection import inputs


def accepted_note(candidate, text, **changes):
    return {'role':'it', 'decision':'accepted', 'notes':text,
        'selection':{'field_id':'f2', 'ref_id':candidate['selected_fields']['f2']}, **changes}


@pytest.mark.parametrize('text', [
    'Only orders after 2026-01-01',
    'Use organization DEMO03 rather than the existing DEMO02',
    'Return one row per supplier, summing quantities',
    'Exclude cancelled orders',
])
def test_active_accepted_business_notes_defer_to_planner_without_losing_choices(text):
    requirement, candidate, runtime, definitions = inputs()
    candidate['field_selection_evidence'] = [accepted_note(candidate, text)]
    before = deepcopy(candidate)
    assert resolve_projection(requirement, candidate, runtime, definitions) is None
    assert candidate == before
    visible = _candidate_view(candidate)
    assert visible['selected_fields'] == before['selected_fields']
    assert visible['selection_guidance'][0]['notes'] == text


@pytest.mark.parametrize('text', ['', '  ', 'Demo', 'test', '测试', '演示'])
def test_empty_or_existing_cosmetic_notes_preserve_plain_deterministic_resolution(text):
    requirement, candidate, runtime, definitions = inputs()
    candidate['field_selection_evidence'] = [accepted_note(candidate, text)]
    before = deepcopy(candidate)
    result = resolve_projection(requirement, candidate, runtime, definitions)
    assert result and result['plan']['pending'] == []
    assert candidate == before


def test_other_neutral_notes_are_preserved_for_planner_without_guessing_intent():
    requirement, candidate, runtime, definitions = inputs()
    candidate['field_selection_evidence'] = [accepted_note(candidate, 'Column mapping confirmed')]
    assert resolve_projection(requirement, candidate, runtime, definitions) is None
    assert _candidate_view(candidate)['selection_guidance'][0]['notes'] == 'Column mapping confirmed'
    assert candidate['selected_fields']['f2'] == 'schema:u9:column:dbo.Orders.Day'


def test_rejected_or_no_longer_selected_notes_do_not_reinterpret_current_mapping():
    requirement, candidate, runtime, definitions = inputs()
    candidate['field_selection_evidence'] = [
        accepted_note(candidate, 'Exclude cancelled orders', decision='rejected'),
        accepted_note(candidate, 'Group by supplier', selection={'field_id':'f2', 'ref_id':'old-ref'}),
    ]
    assert resolve_projection(requirement, candidate, runtime, definitions)
    assert _candidate_view(candidate)['selection_guidance'] == []


@pytest.fixture
def resolution_inputs(tmp_path, monkeypatch):
    requirement, candidate, runtime, definitions = inputs()
    complete = valid_requirement()
    complete.update(requirement)
    complete['fields'] = [dict(field, meaning=field['label']) for field in requirement['fields']]
    runtime.update(source_id='registered', database='Warehouse')
    candidate.update(report_id=complete['report_id'], revision_id=complete['revision_id'],
        requirement_sha256=artifact_hash(complete), schema_records={})
    for resource in runtime['resources']:
        resource.update(source_sha256='a'*64, provenance='synthetic complete metadata')
        for column in resource['columns']:
            ref = 'schema:u9:column:dbo.'+resource['table']+'.'+column['name']
            candidate['schema_records'][ref] = {'ref_id':ref, 'name':column['name']}
    candidate['sha256'] = artifact_hash(candidate)
    path = tmp_path/'runtime.json'; path.write_text(json.dumps(runtime), encoding='utf8')
    calls = []
    def capture(*args):
        calls.append(True)
        return definitions
    monkeypatch.setattr('report_agent.portal.discovery.capture_view_definitions', capture)
    monkeypatch.setattr('report_agent.portal.discovery.enrich_relationship_runtime', lambda job, registry, *args:registry)
    return complete, candidate, {'runtime':str(path)}, tmp_path, calls


def persisted_resolution(values):
    requirement, candidate, job, root, calls = values
    assert resolve_saved_selection(job, requirement, candidate, root, root)
    saved = json.loads((root/'candidate.json').read_text(encoding='utf8'))
    proposal = json.loads((root/('planning-'+saved['sha256']+'.json')).read_text(encoding='utf8'))
    # The formal workflow attaches the frozen proposal to the candidate.
    saved.update(query_contract=proposal['query_contract'], execution_resolution=proposal['execution_resolution'],
        planning_pending=[])
    saved['sha256'] = artifact_hash(saved)
    (root/'candidate.json').write_text(json.dumps(saved), encoding='utf8')
    return saved


def test_same_guidance_cache_is_explicitly_bound_and_idempotent(resolution_inputs):
    requirement, candidate, job, root, calls = resolution_inputs
    saved = persisted_resolution(resolution_inputs)
    assert len(saved['execution_resolution']['guidance_sha256']) == 64
    before = {path.name:path.read_bytes() for path in root.glob('*.json')}
    assert resolve_saved_selection(job, requirement, saved, root, root)
    assert len(calls) == 1
    assert before == {path.name:path.read_bytes() for path in root.glob('*.json')}


@pytest.mark.parametrize('change', ['accepted_notes', 'requirement_guidance', 'requirement_unknowns'])
def test_guidance_change_invalidates_old_resolved_contract_even_when_technical_evidence_matches(resolution_inputs, change):
    from report_agent.portal.relations import extract_relations
    from report_agent.requirements.selected_projection import direct_lineage
    requirement, candidate, job, root, calls = resolution_inputs
    saved = persisted_resolution(resolution_inputs)
    _, _, runtime, definitions = inputs()
    facts = extract_relations(definitions)
    allowed = {('dbo.'+resource['table']).casefold() for resource in runtime['resources']}
    facts['edges'] = [edge for edge in facts['edges'] if edge['left_table'].casefold() in allowed and edge['right_table'].casefold() in allowed]
    facts['scope_roles'] = [role for role in facts['scope_roles'] if role['table'].casefold() in allowed]
    saved['technical_relationship_evidence'] = {'policy':POLICY, 'relations':facts, 'direct_view_lineage':direct_lineage(definitions)}
    if change == 'accepted_notes':
        saved['field_selection_evidence'] = [accepted_note(saved, 'Only orders after 2026-01-01')]
    else:
        requirement['guidance' if change == 'requirement_guidance' else 'unknowns'] = ['Only orders after 2026-01-01']
        saved['requirement_sha256'] = artifact_hash(requirement)
    saved['sha256'] = artifact_hash(saved)
    (root/'candidate.json').write_text(json.dumps(saved), encoding='utf8')
    original = deepcopy(saved)
    assert resolve_saved_selection(job, requirement, saved, root, root) is False
    current = json.loads((root/'candidate.json').read_text(encoding='utf8'))
    assert current['selected_fields'] == original['selected_fields']
    assert current.get('field_selection_evidence') == original.get('field_selection_evidence')
    assert 'query_contract' not in current and 'execution_resolution' not in current
    assert (root/'candidate-history'/(original['sha256']+'.json')).exists()
    if change == 'accepted_notes':
        assert _candidate_view(current)['selection_guidance'][0]['notes'] == 'Only orders after 2026-01-01'


@pytest.mark.parametrize('legacy_policy', [POLICY, 'confirmed-selection-evidenced-id-joins-v10'])
def test_old_cache_without_guidance_digest_cannot_bypass_new_notes(resolution_inputs, legacy_policy):
    requirement, candidate, job, root, calls = resolution_inputs
    saved = persisted_resolution(resolution_inputs)
    saved['execution_resolution']['policy'] = legacy_policy
    saved['selection_resolution_policy'] = legacy_policy
    saved['execution_resolution'].pop('guidance_sha256', None)
    saved['field_selection_evidence'] = [accepted_note(saved, 'Use organization DEMO03 rather than DEMO02')]
    saved['sha256'] = artifact_hash(saved)
    (root/'candidate.json').write_text(json.dumps(saved), encoding='utf8')
    assert resolve_saved_selection(job, requirement, saved, root, root) is False
    assert len(calls) == 2
    current = json.loads((root/'candidate.json').read_text(encoding='utf8'))
    assert current['field_selection_evidence'] == saved['field_selection_evidence']
    assert 'execution_resolution' not in current


def test_changed_cosmetic_note_gets_new_bound_proof_without_reconfirming_fields(resolution_inputs):
    requirement, candidate, job, root, calls = resolution_inputs
    saved = persisted_resolution(resolution_inputs)
    old_proof = deepcopy(saved['execution_resolution'])
    saved['field_selection_evidence'] = [accepted_note(saved, 'Demo')]
    saved['sha256'] = artifact_hash(saved)
    (root/'candidate.json').write_text(json.dumps(saved), encoding='utf8')
    assert resolve_saved_selection(job, requirement, saved, root, root)
    current = json.loads((root/'candidate.json').read_text(encoding='utf8'))
    proposal = json.loads((root/('planning-'+current['sha256']+'.json')).read_text(encoding='utf8'))
    assert proposal['execution_resolution']['guidance_sha256'] != old_proof['guidance_sha256']
    assert current['field_selection_evidence'] == saved['field_selection_evidence']
    assert current['selected_fields'] == saved['selected_fields']
    assert proposal['pending'] == [] and len(calls) == 2
