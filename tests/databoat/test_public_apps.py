import json
import subprocess
import sys
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[2]

def test_demo_delivers_html_without_company_configuration(tmp_path):
    run = subprocess.run([sys.executable, '-m', 'apps.html_reports', '--demo', '--output', str(tmp_path)], cwd=ROOT, capture_output=True, text=True, encoding='utf-8')
    assert run.returncode == 0, run.stderr
    assert list(tmp_path.rglob('*.html'))
    assert 'synthetic' in run.stdout.lower()

@pytest.mark.parametrize('app', ['apps.report_migration', 'apps.html_reports'])
def test_public_command_help(app):
    run = subprocess.run([sys.executable, '-m', app, '--help'], cwd=ROOT, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr

def test_common_contract_distinguishes_no_execution_from_empty_results():
    from core.contracts import QueryOutcome
    with pytest.raises(ValueError):
        QueryOutcome(status='success', columns=('x',), rows=(), executed=False)
    assert QueryOutcome(status='empty', columns=('x',), rows=(), executed=True).executed
    with pytest.raises(ValueError):
        QueryOutcome(status='empty', columns=('x',), rows=((1,),), executed=True)
    with pytest.raises(ValueError):
        QueryOutcome(status='success', columns=('x',), rows=((1, 2),), executed=True)

def test_common_facades_reuse_formal_engine():
    from core.execution import prepare_query
    from report_agent.requirements.execution import prepare_query as original
    from core.semantics import KnowledgeStore
    from core.review import prepare_workset
    assert prepare_query is original
    assert KnowledgeStore.__module__ == 'core.semantics.store'
    assert prepare_workset.__module__ == 'report_agent.review.feedback_workset'
