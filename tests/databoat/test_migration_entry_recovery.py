"""Offline recovery checks: no paid models or enterprise connections."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def migration(monkeypatch):
    from tests.report_agent.test_report_generation_job import (
        GenerationJobTests, Bundle, Candidate, Review,
    )
    import report_agent.migration.generation_job as engine

    fixture = GenerationJobTests()
    fixture.setUp()
    calls = []
    bundle = Bundle(Candidate('SELECT TOP 10 code AS code FROM dbo.new_items'), Review('needs_human'))

    class SyntheticFactory:
        def __init__(self, *args):
            pass

        def build(self, architecture):
            return self

        def run(self, context):
            calls.append(context)
            return SimpleNamespace(bundle=bundle, total_tokens=0, usage_complete=True, usages=(), retries=0)

    monkeypatch.setattr(engine, 'CodexVariantFactory', SyntheticFactory)
    try:
        yield fixture, calls
    finally:
        fixture.tearDown()


@pytest.mark.parametrize('relative_path', [
    'core/framework.py', 'core/execution/namespaces.py', 'core/semantics/store.py',
])
def test_core_code_change_rejects_old_migration_checkpoint(migration, monkeypatch, relative_path):
    from report_agent.migration.generation_job import generate_report

    fixture, calls = migration
    job = fixture.root/'job.json'
    original = generate_report(job, live=True)
    assert original['candidate_generated'] is True
    changed = Path(__file__).resolve().parents[2]/relative_path
    read_bytes = Path.read_bytes

    def changed_bytes(path):
        raw = read_bytes(path)
        return raw+b'\n# isolated simulated implementation change\n' if path.resolve() == changed else raw

    monkeypatch.setattr(Path, 'read_bytes', changed_bytes)
    assert generate_report(job)['input_hash'] != original['input_hash']
    with pytest.raises(ValueError, match='input hash differs'):
        generate_report(job, live=True, resume=True)
    assert len(calls) == 1


def test_identical_migration_resumes_without_another_model_call(migration):
    from report_agent.migration.generation_job import generate_report

    fixture, calls = migration
    first = generate_report(fixture.root/'job.json', live=True)
    resumed = generate_report(fixture.root/'job.json', live=True, resume=True)
    assert resumed['candidate_generated'] is True
    assert first['delivery_sha256'] == resumed['delivery_sha256']
    assert len(calls) == 1
    controls = json.loads((fixture.root/'run/checkpoint.json').read_text())['controls']
    paths = [Path(name).as_posix() for name in controls['implementation']]
    assert any(path.startswith('report_agent/') for path in paths)
    assert 'core/framework.py' in paths
    assert not any('__pycache__' in path or path.endswith('.pyc') for path in paths)


def test_migration_with_approved_knowledge_can_resume(migration):
    from core.semantics import KnowledgeStore
    from report_agent.migration.generation_job import generate_report

    fixture, calls = migration
    store = KnowledgeStore(fixture.root/'knowledge.sqlite')
    store.put(dict(entry_id='code', version=1, term='code', kind='mapping', role='it', reviewer='synthetic',
        status='approved', source_id='synthetic', organization='DEMO', schema_sha256='c'*64,
        valid_from='2026-01-01', scope=['field:code'], raw_feedback_refs=['synthetic:1'],
        content={'column':'dbo.new_items.code'}))
    request = dict(database='knowledge.sqlite', terms=['code'], source_id='synthetic', organization='DEMO',
        schema_sha256='c'*64, on_date='2026-11-24', scope=['field:code'])
    (fixture.root/'knowledge.json').write_text(json.dumps(request), encoding='utf8')
    fixture.job['semantic_knowledge_file'] = 'knowledge.json'
    fixture.write()
    first = generate_report(fixture.root/'job.json', live=True)
    resumed = generate_report(fixture.root/'job.json', live=True, resume=True)
    assert resumed['candidate_generated'] is True
    assert resumed['delivery_sha256'] == first['delivery_sha256']
    assert len(calls) == 1
    controls = json.loads((fixture.root/'run/checkpoint.json').read_text())['controls']
    snapshot = json.loads((fixture.root/'run/inputs/semantic-knowledge.json').read_text())
    assert controls['semantic_knowledge']['receipt'] is None
    assert snapshot['receipt']['entries'][0]['entry_id'] == 'code'


def test_core_cli_forwards_migration_resume(monkeypatch, tmp_path, capsys):
    from core import __main__ as cli

    task = tmp_path/'task.json'
    task.write_text(json.dumps({'application':'report_migration'}), encoding='utf8')
    calls = []

    class FakeFramework:
        def __init__(self, config):
            pass

        def run(self, task, **options):
            calls.append((task, options))
            return {'state':'candidate_generated'}

    monkeypatch.setattr(cli, 'Framework', FakeFramework)
    monkeypatch.setattr('sys.argv', ['core', '--config', 'platform.json', '--task', str(task), '--live', '--resume'])
    cli.main()
    assert calls == [(str(task), {'live':True, 'resume':True})]
    assert json.loads(capsys.readouterr().out)['state'] == 'candidate_generated'


def test_core_cli_resumes_the_same_bound_migration_job(migration, monkeypatch, capsys):
    from core import __main__ as cli
    from core.semantics import KnowledgeStore

    fixture, calls = migration
    KnowledgeStore(fixture.root/'knowledge.sqlite')
    config = fixture.root/'platform.json'
    config.write_text(json.dumps({'schema_version':1, 'knowledge_db':'knowledge.sqlite', 'output':'framework-runs'}), encoding='utf8')
    context = dict(terms=['code'], source_id='synthetic', organization='DEMO', schema_sha256='c'*64,
        on_date='2026-11-24', scope=['field:code'])
    task = fixture.root/'task.json'
    task.write_text(json.dumps({'application':'report_migration', 'job':'job.json', 'knowledge_context':context}), encoding='utf8')
    arguments = ['core', '--config', str(config), '--task', str(task), '--live']
    monkeypatch.setattr('sys.argv', arguments)
    cli.main()
    first = json.loads(capsys.readouterr().out.splitlines()[-1])
    monkeypatch.setattr('sys.argv', arguments+['--resume'])
    cli.main()
    resumed = json.loads(capsys.readouterr().out)
    assert resumed['candidate_generated'] is True
    assert resumed['delivery_sha256'] == first['delivery_sha256']
    assert len(calls) == 1


@pytest.mark.parametrize('application', ['html_reports', 'data_qa'])
def test_core_cli_rejects_resume_for_other_applications_before_dispatch(monkeypatch, tmp_path, capsys, application):
    from core import __main__ as cli

    task = tmp_path/'task.json'
    task.write_text(json.dumps({'application':application}), encoding='utf8')

    def no_dispatch(config):
        pytest.fail('Unsupported resume must be rejected before framework initialization')

    monkeypatch.setattr(cli, 'Framework', no_dispatch)
    monkeypatch.setattr('sys.argv', ['core', '--config', 'platform.json', '--task', str(task), '--resume'])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    assert '--resume is only supported for report_migration' in capsys.readouterr().err
