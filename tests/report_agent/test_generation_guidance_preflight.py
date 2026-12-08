"""Formal role guidance validation happens before any model runtime exists."""
import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from report_agent.migration.generation_job import generate_report
from report_agent.skills import skill_context


spec = importlib.util.spec_from_file_location(
    'guidance_preflight_fixture',
    Path(__file__).with_name('test_generation_evidence_feedback_integration.py'),
)
fixture = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = fixture
spec.loader.exec_module(fixture)
job = fixture.job


def configure(root, *, status='source_template_guidance', role='monolithic'):
    guide = dict(
        id='SYSTEM_TEST_SYNTHETIC:original-template', report_id='test', roles=[role],
        instruction='Preserve the original template intent',
        source_refs=['SYSTEM_TEST_SYNTHETIC:source:1'], status=status,
        origin='user_original_u8_cpt_rule_sheet', human_approved=False,
        confirmed_company_review=False, business_approved=False,
    )
    path = root/'job.json'
    config = json.loads(path.read_text(encoding='utf-8'))
    config['human_guides_file'] = 'guides.json'
    config['preparation'] = 'expert' if role == 'data_expert' else 'planner_direct'
    # This test is about local guidance, with no evidence-feedback transport.
    config['evidence_feedback'] = {'enabled': False}
    path.write_text(json.dumps(config), encoding='utf-8')
    (root/'guides.json').write_text(json.dumps([guide]), encoding='utf-8')
    return path, guide


@pytest.mark.parametrize('role', ['monolithic', 'data_expert'])
def test_nonlive_preflight_reports_applicable_guidance_rejection_without_runtime(job, role):
    root, _ = job
    path, _ = configure(root, role=role)
    with patch('report_agent.migration.generation_job.CodexExecClient') as client, \
         patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
        result = generate_report(path, live=False)
    client.assert_not_called()
    factory.assert_not_called()
    assert result['state'] == 'preflight'
    assert result['initial_generation_suppressed_for_unavailable_guidance'] is True
    assert any(task['kind'] == 'source_guidance_unavailable'
               and task['reason_code'] == 'role_serialization_rejected'
               and task['role'] == role
               and task['owner'] == 'framework_manager'
               and task['requires_company_answer'] is False
               for task in result['technical_tasks'])
    assert result['database_accessed'] is result['sql_executed'] is result['codex_invoked'] is False
    assert not (root/'run').exists()


@pytest.mark.parametrize('role', ['monolithic', 'data_expert'])
def test_invalid_guidance_live_keeps_complete_template_without_model_construction(job, role):
    root, _ = job
    path, _ = configure(root, role=role)
    original = (root/'source.cpt').read_bytes()
    with patch('report_agent.migration.generation_job.CodexExecClient',
               side_effect=AssertionError('Synthetic test forbids runtime construction')) as client, \
         patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
        result = generate_report(path, live=True)
    client.assert_not_called()
    factory.assert_not_called()
    assert result['report_delivered'] and Path(result['delivery_file']).is_file()
    assert b'<Report name="page"' in Path(result['delivery_file']).read_bytes()
    assert (root/'source.cpt').read_bytes() == original
    assert result['model_attempted'] is result['codex_invoked'] is result['human_approved'] is False
    assert result['all_business_data_implemented'] is result['candidate_generated'] is False
    assert result['generation_tokens'] == result['preparation_tokens'] == 0
    assert any(task.get('reason_code') == 'role_serialization_rejected'
               for task in result['technical_tasks'])


def test_supported_guidance_preserves_source_origin_and_false_approval_flags(job):
    root, _ = job
    path, guide = configure(root, status='human_guidance')
    original = (root/'guides.json').read_bytes()
    with patch('report_agent.migration.generation_job.CodexExecClient') as client:
        result = generate_report(path, live=False)
    client.assert_not_called()
    assert not result['initial_generation_suppressed_for_unavailable_guidance']
    assert result['technical_tasks'] == []
    assert (root/'guides.json').read_bytes() == original
    experience = skill_context('monolithic', {'report_id': 'test', 'human_guides': [guide]})
    assert experience['human_guides'] == [guide]
    assert experience['human_approved'] is False
    assert guide['origin'] == 'user_original_u8_cpt_rule_sheet'
    assert guide['human_approved'] is guide['confirmed_company_review'] is guide['business_approved'] is False
