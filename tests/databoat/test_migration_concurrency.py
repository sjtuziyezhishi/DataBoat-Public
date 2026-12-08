"""Synthetic direct-CPT concurrency checks: threads, fake runtime, no enterprise IO."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from threading import Event
from time import monotonic
from types import SimpleNamespace

import pytest


@pytest.fixture
def synthetic_migration(monkeypatch):
    from tests.report_agent.test_report_generation_job import GenerationJobTests, Bundle, Candidate, Review
    import report_agent.migration.generation_job as engine

    fixture = GenerationJobTests()
    fixture.setUp()
    calls = []
    runtimes = []

    class SyntheticClient:
        def __init__(self, config):
            self.config = config
            runtimes.append(config)

    class SyntheticFactory:
        def __init__(self, *args):
            pass

        def build(self, architecture):
            return self

        def run(self, context):
            calls.append(context)
            return SimpleNamespace(bundle=Bundle(Candidate('SELECT TOP 10 code AS code FROM dbo.new_items'),
                Review('needs_human')), total_tokens=0, usage_complete=True, usages=(), retries=0)

    monkeypatch.setattr(engine, 'CodexExecClient', SyntheticClient)
    monkeypatch.setattr(engine, 'CodexVariantFactory', SyntheticFactory)
    try:
        yield SimpleNamespace(fixture=fixture, root=fixture.root, job=fixture.root/'job.json',
            output=fixture.root/'run', engine=engine, calls=calls, runtimes=runtimes)
    finally:
        fixture.tearDown()


@pytest.mark.parametrize('phase', ['initialization', 'checkpoint', 'runtime', 'delivery'])
def test_synthetic_same_output_resume_fails_fast_before_second_live_initialization(synthetic_migration, monkeypatch, phase):
    case = synthetic_migration
    engine = case.engine
    baseline = engine.generate_report(case.job)
    entered = Event()
    release = Event()
    reached = []
    original_client = engine.CodexExecClient
    original_checkpoint = engine.CheckpointStore
    original_delivery = engine.deliver_partial_report
    original_mkdir = Path.mkdir

    def gate():
        reached.append(phase)
        if len(reached) > 1 and not release.is_set():
            raise AssertionError('Concurrent synthetic run entered the active '+phase+' phase')
        entered.set()
        assert release.wait(15), 'Synthetic owner was not released'

    def client(config):
        if case.runtimes and not release.is_set():
            raise AssertionError('Concurrent synthetic run constructed a second runtime')
        result = original_client(config)
        if phase == 'runtime':
            gate()
        return result

    def checkpoint(*args, **options):
        result = original_checkpoint(*args, **options)
        if phase == 'checkpoint':
            gate()
        return result

    def delivery(*args, **options):
        if phase == 'delivery':
            gate()
        return original_delivery(*args, **options)

    def mkdir(path, *args, **options):
        if phase == 'initialization' and path == case.output:
            gate()
        return original_mkdir(path, *args, **options)

    monkeypatch.setattr(engine, 'CodexExecClient', client)
    monkeypatch.setattr(engine, 'CheckpointStore', checkpoint)
    monkeypatch.setattr(engine, 'deliver_partial_report', delivery)
    monkeypatch.setattr(Path, 'mkdir', mkdir)
    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(engine.generate_report, case.job, live=True, resume=True)
        try:
            assert entered.wait(10), 'Synthetic owner did not reach its blocked phase'
            # Read-only preflight remains available even while live output is owned.
            assert engine.generate_report(case.job)['input_hash'] == baseline['input_hash']
            started = monotonic()
            with pytest.raises(OSError):
                engine.generate_report(case.job, live=True, resume=True)
            assert monotonic()-started < 5, 'OS acquisition must fail fast instead of waiting for the owner'
            assert len(reached) == 1
            assert len(case.runtimes) == (0 if phase in {'initialization','checkpoint'} else 1)
        finally:
            release.set()
        result = first.result(timeout=10)
    assert result['candidate_generated'] and result['report_delivered']
    assert len(case.calls) == 1
    assert result['input_hash'] == baseline['input_hash']
    controls = json.loads((case.output/'checkpoint.json').read_text(encoding='utf8'))['controls']
    assert 'lock' not in controls
    # File existence does not retain ownership: a later ordinary resume works.
    resumed = engine.generate_report(case.job, live=True, resume=True)
    assert resumed['delivery_sha256'] == result['delivery_sha256']
    assert resumed['input_hash'] == result['input_hash']
    assert len(case.calls) == 1


def test_synthetic_nonlive_preflight_never_acquires_or_creates_output_lock(synthetic_migration, monkeypatch):
    case = synthetic_migration
    import report_agent.requirements.workflow as workflow

    def forbidden_lock(*args):
        pytest.fail('Nonlive preflight must not acquire an output lock')

    monkeypatch.setattr(workflow, '_lock', forbidden_lock)
    before = set(case.root.iterdir())
    result = case.engine.generate_report(case.job)
    assert result['state'] == 'preflight'
    assert set(case.root.iterdir()) == before
    assert not case.output.exists() and not case.runtimes and not case.calls


def test_synthetic_live_error_releases_output_lock_for_explicit_resume(synthetic_migration, monkeypatch):
    case = synthetic_migration
    config = case.engine.CodexExecConfig

    def invalid_config(*args, **options):
        raise ValueError('Synthetic deterministic runtime configuration failure')

    monkeypatch.setattr(case.engine, 'CodexExecConfig', invalid_config)
    with pytest.raises(ValueError, match='Synthetic deterministic'):
        case.engine.generate_report(case.job, live=True)
    assert not case.runtimes and not case.calls
    monkeypatch.setattr(case.engine, 'CodexExecConfig', config)
    result = case.engine.generate_report(case.job, live=True, resume=True)
    assert result['candidate_generated'] and len(case.calls) == 1
