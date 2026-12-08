"""Synthetic offline CPT feedback ingestion: temporary stores and fake models only."""
import hashlib
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.semantics import KnowledgeStore
from report_agent.migration.generation_job import generate_report
from report_agent.review.archive import archive_records
from report_agent.review.feedback_workset import prepare_workset


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def observations(database):
    with sqlite3.connect(database) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='knowledge_observations'").fetchone():
            return []
        return [json.loads(row[0]) for row in db.execute('SELECT record FROM knowledge_observations ORDER BY sha256')]


@pytest.fixture
def synthetic_migration(monkeypatch):
    from tests.report_agent.test_report_generation_job import GenerationJobTests, Bundle, Candidate, Review
    import report_agent.migration.generation_job as engine

    fixture = GenerationJobTests()
    fixture.setUp()
    root = fixture.root
    database = root/'semantic.sqlite'
    KnowledgeStore(database)
    request = dict(database=database.name, terms=['code'], source_id='synthetic', organization='DEMO',
        schema_sha256='c'*64, on_date='2026-11-25', scope=['field:code'])
    (root/'knowledge.json').write_text(json.dumps(request), encoding='utf8')
    archive = archive_records(root/'archive', fixture.job['report_id'], 'Synthetic report', 'synthetic', 'reviews', [
        {'id':1, 'payload':json.dumps({'reviewer':'Synthetic fixture reviewer', 'role':'finance',
            'notes':'Preserve synthetic code', 'answers':[{'question_id':'q1', 'question_revision':'revision-1',
                'title':'Synthetic code rule', 'note':'Preserve synthetic code'}]})},
        {'id':2, 'payload':json.dumps({'reviewer':'Synthetic fixture reviewer', 'role':'it',
            'notes':'Unconfirmed synthetic observation'})}])
    prepare_workset(archive['directory'], root/'workset', 'a'*64, 'b'*64)
    resolution = root/'workset/resolution.json'
    ledger = read(resolution)
    ledger['entries'][0]['instruction_confirmed'] = True
    resolution.write_text(json.dumps(ledger), encoding='utf8')
    fixture.job.update(semantic_knowledge_file='knowledge.json', feedback_resolution_file='workset/resolution.json')
    fixture.write()
    calls = []
    runtimes = []

    class SyntheticClient:
        def __init__(self, config):
            self.config = config
            runtimes.append(config)

    class SyntheticFactory:
        def __init__(self, client, context):
            self.context = context

        def build(self, architecture):
            return self

        def run(self, context):
            calls.append(self.context)
            return SimpleNamespace(bundle=Bundle(Candidate('SELECT TOP 10 code AS code FROM dbo.new_items'),
                Review('needs_human')), total_tokens=0, usage_complete=True, usages=(), retries=0)

    monkeypatch.setattr(engine, 'CodexExecClient', SyntheticClient)
    monkeypatch.setattr(engine, 'CodexVariantFactory', SyntheticFactory)
    try:
        yield SimpleNamespace(fixture=fixture, root=root, database=database, resolution=resolution,
            calls=calls, runtimes=runtimes, job=root/'job.json')
    finally:
        fixture.tearDown()


def test_synthetic_live_cpt_captures_raw_feedback_before_runtime_without_approval(synthetic_migration, monkeypatch):
    case = synthetic_migration
    import report_agent.migration.generation_job as engine
    runtime = engine.CodexExecClient
    source_files = {path:path.read_bytes() for path in case.resolution.parent.rglob('*') if path.is_file()}

    def checked_runtime(config):
        assert len(observations(case.database)) == 2
        assert (case.root/'run/checkpoint.json').is_file()
        assert (case.root/'run/inputs/human-guides.json').is_file()
        return runtime(config)

    monkeypatch.setattr(engine, 'CodexExecClient', checked_runtime)
    result = generate_report(case.job, live=True)
    assert result['candidate_generated'] is True
    saved = observations(case.database)
    assert len(saved) == 2
    assert {row['feedback_ref'] for row in saved} == {'synthetic:reviews:1', 'synthetic:reviews:2'}
    assert all(row['status'] == 'observed' and row['automatic_approval'] is False for row in saved)
    original = next(row['original_record']['original'] for row in saved if row['feedback_ref'].endswith(':1'))
    assert json.loads(original['payload'])['answers'][0]['question_revision'] == 'revision-1'
    assert all(row['parent_sha256'] == 'a'*64 and row['candidate_sha256'] == 'b'*64 for row in saved)
    with sqlite3.connect(case.database) as db:
        assert db.execute('SELECT COUNT(*) FROM confirmed_knowledge').fetchone()[0] == 0
    assert all(path.read_bytes() == raw for path, raw in source_files.items())
    assert any(guide['instruction'].startswith('Preserve synthetic code') and guide['human_approved'] is False
        for guide in case.calls[0].human_guides)
    capture = result['feedback_capture']
    assert capture['state'] == 'captured'
    receipt = read(Path(capture['receipt_file']))
    assert receipt['observation_sha256s'] == sorted(row['sha256'] for row in saved)


def test_synthetic_preflight_never_captures_feedback(synthetic_migration):
    case = synthetic_migration
    before = case.database.read_bytes()
    result = generate_report(case.job)
    assert result['state'] == 'preflight'
    assert not observations(case.database)
    assert case.database.read_bytes() == before
    assert not (case.root/'run').exists()
    assert not case.calls and not case.runtimes


def test_synthetic_resume_is_idempotent_with_no_additional_model_calls(synthetic_migration):
    case = synthetic_migration
    first = generate_report(case.job, live=True)
    stored = observations(case.database)
    assert len(stored) == 2
    checkpoint = (case.root/'run/checkpoint.json').read_bytes()
    second = generate_report(case.job, live=True, resume=True)
    assert observations(case.database) == stored
    assert len(case.calls) == 1
    assert second['input_hash'] == first['input_hash']
    assert second['delivery_sha256'] == first['delivery_sha256']
    assert (case.root/'run/checkpoint.json').read_bytes() == checkpoint
    assert Path(first['feedback_capture']['receipt_file']).is_file()
    assert second['feedback_capture']['receipt_file'] != first['feedback_capture']['receipt_file']
    controls = read(case.root/'run/checkpoint.json')['controls']
    assert 'feedback_capture' not in controls


def test_synthetic_capture_failure_preserves_cpt_and_retry_history(synthetic_migration, monkeypatch):
    case = synthetic_migration
    import report_agent.knowledge.lifecycle as lifecycle
    actual = lifecycle.capture_feedback

    def unavailable(*args):
        raise sqlite3.OperationalError('synthetic storage unavailable')

    monkeypatch.setattr(lifecycle, 'capture_feedback', unavailable)
    first = generate_report(case.job, live=True)
    assert first['candidate_generated'] is True and first['report_delivered'] is True
    assert Path(first['delivery_file']).is_file()
    assert first['feedback_capture']['state'] == 'failed'
    failure_path = Path(first['feedback_capture']['receipt_file'])
    failure = failure_path.read_bytes()
    assert read(failure_path)['error_type'] == 'OperationalError'
    assert any(task['kind'] == 'feedback_capture_failed' and task['owner'] == 'framework_manager'
        and task['requires_company_answer'] is False for task in first['technical_tasks'])
    assert not observations(case.database)
    monkeypatch.setattr(lifecycle, 'capture_feedback', actual)
    second = generate_report(case.job, live=True, resume=True)
    assert second['feedback_capture']['state'] == 'captured'
    assert len(observations(case.database)) == 2
    assert len(case.calls) == 1
    assert failure_path.read_bytes() == failure
    assert Path(second['feedback_capture']['receipt_file']) != failure_path
    assert read(Path(second['feedback_capture']['receipt_file']))['attempt'] == 2
    assert first['input_hash'] == second['input_hash']


def test_synthetic_terminal_resume_keeps_prior_manager_tasks_and_only_retries_capture(synthetic_migration):
    case = synthetic_migration
    # Pinned but unavailable synthetic preparation metadata takes the existing
    # terminal-feedback recovery branch, without a transport or enterprise IO.
    inventory = case.root/'inventory.json'
    inventory.write_bytes(b'{}')
    case.fixture.job['evidence_feedback'] = dict(enabled=True, max_revisions=1,
        inventory_file=inventory.name, inventory_sha256=hashlib.sha256(inventory.read_bytes()).hexdigest())
    case.fixture.write()
    first = generate_report(case.job, live=True)
    result_path = case.root/'run/result.json'
    saved = read(result_path)
    prior_task = dict(kind='synthetic_prior_transport_failure', owner='framework_manager', requires_company_answer=False)
    saved['technical_tasks'].append(prior_task)
    result_path.write_text(json.dumps(saved), encoding='utf8')
    runtimes = len(case.runtimes)
    resumed = generate_report(case.job, live=True, resume=True)
    assert prior_task in resumed['technical_tasks']
    assert read(result_path)['technical_tasks'] == resumed['technical_tasks']
    assert len(case.runtimes) == runtimes
    assert len(case.calls) == 1
    assert len(observations(case.database)) == 2
    assert resumed['delivery_sha256'] == first['delivery_sha256']
    assert resumed['feedback_capture']['attempt'] == 2


@pytest.mark.parametrize('missing', ['semantic_knowledge_file', 'feedback_resolution_file'])
def test_synthetic_unconfigured_jobs_keep_legacy_behavior(synthetic_migration, missing):
    case = synthetic_migration
    del case.fixture.job[missing]
    case.fixture.write()
    result = generate_report(case.job, live=True)
    assert result['candidate_generated'] is True
    assert not observations(case.database)
    assert 'feedback_capture' not in result
    assert not (case.root/'run/feedback-capture').exists()


@pytest.mark.parametrize('conflict', ['report', 'source_hash', 'resume', 'output_exists'])
def test_synthetic_input_conflicts_do_not_capture_or_call_models(synthetic_migration, conflict):
    case = synthetic_migration
    if conflict == 'report':
        ledger = read(case.resolution)
        ledger['report_id'] = 'wrong-synthetic-report'
        case.resolution.write_text(json.dumps(ledger), encoding='utf8')
    elif conflict == 'source_hash':
        ledger = read(case.resolution)
        source = case.resolution.parent/ledger['entries'][0]['source']['path']
        source.write_text('{}', encoding='utf8')
    elif conflict == 'resume':
        generate_report(case.job, live=True)
        if observations(case.database):
            with sqlite3.connect(case.database) as db:
                db.execute('DELETE FROM knowledge_observations')
        case.calls.clear()
        case.runtimes.clear()
        case.fixture.job['max_rows'] = 11
        case.fixture.write()
    else:
        (case.root/'run').mkdir()
    with pytest.raises(ValueError):
        generate_report(case.job, live=True, resume=conflict == 'resume')
    assert not observations(case.database)
    assert not case.calls and not case.runtimes
