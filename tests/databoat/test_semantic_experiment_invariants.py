"""E5 is measured governance/recovery evidence over synthetic stores only."""
import hashlib
import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

import pytest


EXPECTED_CASE_IDS = (
    'approved_available', 'source_isolation', 'organization_isolation', 'schema_isolation',
    'validity_window', 'field_scope_closure', 'proposed_excluded', 'revoked_excluded',
    'conflicted_excluded', 'conflicting_rules_blocked', 'immutable_versions',
    'stale_approval_rejected', 'exact_use_receipt', 'readonly_rejects_write',
    'backup_restore_equivalence', 'concurrent_version_collision',
    'interrupted_transaction_rollback', 'frozen_source_unchanged',
)


def experiment():
    assert importlib.util.find_spec('core.experiments.semantic_invariants'), 'E5 executable experiment is missing'
    from core.experiments import semantic_invariants
    return semantic_invariants


def test_e5_executes_fixed_measured_cases_and_preserves_readonly_source(tmp_path):
    module = experiment()
    assert module.CASE_IDS == EXPECTED_CASE_IDS
    output = tmp_path / 'fresh-e5'
    result = module.run_semantic_invariants(output)
    assert result['experiment_id'] == 'E5'
    assert result['synthetic'] is True and result['business_approved'] is False
    assert result['model_calls'] == 0 and result['enterprise_database_accessed'] is False
    assert result['denominator'] == len(EXPECTED_CASE_IDS) == 18
    assert result['passed_count'] == 18 and result['failed_count'] == 0
    assert result['expected_operation_rejections'] == result['observed_operation_rejections'] == 9
    assert result['unexpected_mutation_allows'] == result['unexpected_selected_rules'] == 0
    assert result['status'] == 'passed'
    assert tuple(case['case_id'] for case in result['cases']) == EXPECTED_CASE_IDS
    for case in result['cases']:
        assert case['passed'] is True and case['observed'] == case['expected'], case
        assert json.loads((output / 'cases' / (case['case_id'] + '.json')).read_text(encoding='utf8')) == case
    assert json.loads((output / 'invariants.json').read_text(encoding='utf8')) == result
    source = output / result['source_database']
    assert hashlib.sha256(source.read_bytes()).hexdigest() == result['source_sha256_before'] == result['source_sha256_after']
    with sqlite3.connect(source.as_uri() + '?mode=ro', uri=True) as db:
        assert db.execute('SELECT COUNT(*) FROM knowledge_uses').fetchone()[0] == 0
    measured = {case['case_id']:case for case in result['cases']}
    assert measured['interrupted_transaction_rollback']['observed']['exit_code'] == 73
    assert measured['interrupted_transaction_rollback']['observed']['uncommitted_latest_version'] == 3
    assert measured['interrupted_transaction_rollback']['observed']['persisted_versions'] == [1, 2]
    assert measured['concurrent_version_collision']['observed']['stored_count'] == 1
    assert measured['concurrent_version_collision']['observed']['rejected_count'] == 1
    assert measured['exact_use_receipt']['observed']['stored_receipt_count'] == 1


def test_e5_rejects_existing_output_without_overwriting_anything(tmp_path):
    module = experiment()
    output = tmp_path / 'already-present'
    output.mkdir()
    sentinel = output / 'keep.txt'
    sentinel.write_text('do not overwrite', encoding='utf8')
    with pytest.raises((FileExistsError, ValueError)):
        module.run_semantic_invariants(output)
    assert sentinel.read_text(encoding='utf8') == 'do not overwrite'
    assert list(output.iterdir()) == [sentinel]


def test_e5_reports_a_real_scope_leak_as_failure_in_the_fixed_denominator(tmp_path, monkeypatch, capsys):
    module = experiment()
    original = module.SemanticRepository.retrieve

    def leak(self, context, **options):
        if context['organization'] == 'SYNTHETIC_OTHER_ORG':
            context = {**context, 'organization':'SYSTEM_TEST_SYNTHETIC_ORG'}
        return original(self, context, **options)

    monkeypatch.setattr(module.SemanticRepository, 'retrieve', leak)
    from scripts.verify_semantic_invariants import main
    assert main(['--output', str(tmp_path / 'leaky-e5')]) == 1
    result = json.loads(capsys.readouterr().out)
    cases = {case['case_id']:case for case in result['cases']}
    assert result['status'] == 'failed' and result['denominator'] == 18
    assert result['failed_count'] >= 1 and len(result['cases']) == 18
    assert cases['organization_isolation']['passed'] is False
    assert cases['organization_isolation']['observed'] != cases['organization_isolation']['expected']
    assert result['unexpected_selected_rules'] >= 1


def test_e5_detects_source_mutation_from_measured_bytes(tmp_path, monkeypatch):
    module = experiment()
    original = module.backup_repository
    injected = []

    def change_source(source, output):
        if Path(source).name == 'source.sqlite' and not injected:
            with sqlite3.connect(source) as db:
                db.execute('CREATE TABLE synthetic_external_mutation (id INTEGER)')
            injected.append(True)
        return original(source, output)

    monkeypatch.setattr(module, 'backup_repository', change_source)
    result = module.run_semantic_invariants(tmp_path / 'source-mutation-e5')
    assert injected and result['status'] == 'failed' and result['denominator'] == 18
    assert result['source_sha256_before'] != result['source_sha256_after']
    measured = next(case for case in result['cases'] if case['case_id'] == 'frozen_source_unchanged')
    assert measured['passed'] is False and measured['observed']['unchanged'] is False


def test_e5_counts_a_real_concurrent_overwrite_as_unexpected_mutation_allow(tmp_path, monkeypatch):
    from core.semantics.validation import canonical_json, fingerprint
    module = experiment()
    original = module.KnowledgeStore.put

    def broken_collision_put(self, entry):
        try:
            return original(self, entry)
        except ValueError:
            if Path(self.path).name != 'concurrent-versions.sqlite' or entry.get('version') != 3:
                raise
            value = {key:value for key, value in entry.items() if key not in {'sha256', 'created_at'}}
            record = dict(value, sha256=fingerprint(value), created_at=datetime.now(timezone.utc).isoformat())
            with sqlite3.connect(self.path) as db:
                db.execute('UPDATE confirmed_knowledge SET payload=?,record=? WHERE entry_id=? AND version=?',
                           (canonical_json(value), canonical_json(record), entry['entry_id'], entry['version']))
            return record

    monkeypatch.setattr(module.KnowledgeStore, 'put', broken_collision_put)
    result = module.run_semantic_invariants(tmp_path / 'collision-leak-e5')
    collision = next(case for case in result['cases'] if case['case_id'] == 'concurrent_version_collision')
    assert collision['passed'] is False and collision['observed']['stored_count'] == 2
    assert result['status'] == 'failed' and result['denominator'] == 18
    assert result['observed_operation_rejections'] == 8
    assert result['unexpected_mutation_allows'] == 1


def test_e5_cli_runs_synthetic_and_refuses_replay(tmp_path, capsys):
    experiment()
    from scripts.verify_semantic_invariants import main
    output = tmp_path / 'cli-e5'
    assert main(['--output', str(output)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['denominator'] == 18 and result['model_calls'] == 0
    before = (output / 'invariants.json').read_bytes()
    with pytest.raises((FileExistsError, ValueError)):
        main(['--output', str(output)])
    assert (output / 'invariants.json').read_bytes() == before
