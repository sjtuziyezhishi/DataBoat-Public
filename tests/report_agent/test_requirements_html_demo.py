from pathlib import Path

from report_agent.requirements.demo import build_demo


def test_demo_waits_then_runs_real_local_sql_without_claiming_enterprise_success(tmp_path):
    waiting=build_demo(tmp_path/'demo')
    assert waiting['state']=='awaiting_confirmation'
    delivered=build_demo(tmp_path/'demo',approve=True)
    assert delivered['state']=='html_ready'
    assert delivered['synthetic'] is True
    assert delivered['enterprise_database_accessed'] is False
    page=Path(delivered['html']).read_text(encoding='utf8')
    assert 'DEMO-001' in page and 'DEMO-002' in page
    assert 'OTHER-ORG' not in page
    assert '合成' in page
