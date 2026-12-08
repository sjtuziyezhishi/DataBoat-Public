"""Candidate interface-only proofs use the same AST comment copy as execution.

All CPTs, SQL, namespaces and result-field names below are synthetic. No
transport may be created for this complete-interface absence proof.
"""
import hashlib
from pathlib import Path

import pytest

from report_agent.evaluation import registered_broker as b


def sha_text(value): return hashlib.sha256(value.encode()).hexdigest()


def fixture(tmp_path, monkeypatch, candidate_sql, *, reference_sql='SELECT value AS required FROM dbo.items'):
    def workbook(name, datasets):
        path = tmp_path / name
        path.write_text('<WorkBook><TableDataMap>' + ''.join('<TableData name="' + dataset +
            '"><Connection><DatabaseName>test</DatabaseName></Connection><Query><![CDATA[' + query +
            ']]></Query></TableData>' for dataset, query in datasets) + '</TableDataMap></WorkBook>')
        return path
    ref = workbook('reference.cpt', [('source', reference_sql)])
    queries = [('main', candidate_sql), ('auxiliary', 'SELECT TOP (2) value AS unrelated FROM dbo.items')]
    candidate = workbook('candidate.cpt', queries)
    spec = {'id': 'logical', 'reference_scope': 'missing_reference_fields', 'reference_dataset': 'source',
        'candidate_dataset': None, 'ordered': False, 'candidate_absence_reason': 'Complete independently gated synthetic inventory'}
    resource = {'database': 'warehouse', 'schema': 'dbo', 'table': 'items', 'source_sha256': 'a' * 64,
        'provenance': 'synthetic complete schema', 'columns': [{'name': 'value', 'type': 'nvarchar', 'ordinal_position': 1}]}
    runtime = {'registry_resources': [resource], 'transport_config': {'database': 'warehouse'},
        'dataset_connections': {'reference': {'test': 'warehouse'}, 'candidate': {'test': 'warehouse'}}}
    config = {'view_contracts': [spec], 'reference_cpt_sha256': b.sha(ref),
        'resources': {'logical': {'query_sha256': sha_text(reference_sql)}}, 'runtime': runtime}
    request = {'artifact_role': 'candidate', 'views': [spec], 'cpt': str(candidate), 'cpt_sha256': b.sha(candidate),
        'reference_cpt': str(ref), 'max_rows': 2, 'context': {'target_id': 'synthetic', 'data_version': 'fixed', 'parameters': {}}}
    def forbidden(*args, **kwargs): pytest.fail('Interface proof cannot create a database transport')
    monkeypatch.setattr(b, 'make_transport', forbidden)
    return config, request, queries


@pytest.mark.parametrize('query', [
    '/* explanation */ SELECT TOP (2) i.value AS other FROM dbo.items i',
    '/* alias explanation */ SELECT TOP (2) other = i.value FROM dbo.items i',
    '/* alias explanation */ SELECT TOP (2) i.value AS [Other Value] FROM dbo.items i',
    '-- explanation\nSELECT TOP (2) i.value AS other FROM dbo.items i',
    'SELECT TOP (2) i.value AS other FROM dbo.items i /* trailing explanation */;',
    'SELECT TOP (2) i./* field explanation */value AS other FROM dbo./* table explanation */items i',
    '/* CTE explanation */ WITH kept AS (SELECT value FROM dbo.items) SELECT TOP (2) k.value AS other FROM kept k',
])
def test_complete_candidate_absence_accepts_lawful_comments_without_changing_raw_pins(tmp_path, monkeypatch, query):
    config, request, queries = fixture(tmp_path, monkeypatch, query)
    candidate = Path(request['cpt']); before = candidate.read_bytes()
    packet = b.execute(request, config); proof = packet['scope_absence_certification']
    assert packet['views'] == {} and packet['query_executed'] is False
    assert proof['candidate_field_absence_verified'] is True
    assert proof['missing_reference_fields'] == ['required']
    assert len(proof['candidate_output_inventory']) == 2
    assert [row['raw_query_sha256'] for row in proof['candidate_output_inventory']] == [sha_text(query) for _, query in queries]
    assert candidate.read_bytes() == before and proof['candidate_cpt_sha256'] == request['cpt_sha256']


def test_commented_reference_interface_preserves_original_reference_query_pin(tmp_path, monkeypatch):
    config, request, _ = fixture(tmp_path, monkeypatch, 'SELECT TOP (2) value AS other FROM dbo.items',
        reference_sql='/* source explanation */ SELECT value AS required FROM dbo.items')
    packet = b.execute(request, config)
    assert packet['scope_absence_certification']['missing_reference_fields'] == ['required']
    assert packet['scope_absence_certification']['reference_cpt_sha256'] == config['reference_cpt_sha256']


@pytest.mark.parametrize('query', [
    '/* explanation */ SELECT TOP (2) secret AS other FROM dbo.items',
    '/* explanation */ SELECT TOP (2) value AS other FROM forbidden.dbo.items',
    '/* explanation */ SELECT TOP (2) value AS other FROM dbo.items; DELETE FROM dbo.items',
    '/* explanation */ SELECT TOP (2) value AS other INTO dbo.forbidden_copy FROM dbo.items',
    '/* explanation */ SELECT TOP (2) dbo.opaque(value) AS other FROM dbo.items',
    '/* explanation */ SELECT TOP (2) value AS other FROM dbo.items ORDER BY secret',
    '/* explanation */ SELECT TOP (2) value AS other FROM dbo.items ORDER BY (SELECT MAX(secret) FROM forbidden.dbo.items)',
])
def test_comment_normalization_never_weakens_interface_physical_or_readonly_gates(tmp_path, monkeypatch, query):
    config, request, _ = fixture(tmp_path, monkeypatch, query)
    with pytest.raises(ValueError): b.execute(request, config)


def test_required_name_in_any_commented_candidate_refuses_absence(tmp_path, monkeypatch):
    config, request, _ = fixture(tmp_path, monkeypatch,
        '/* lawful explanation */ SELECT TOP (2) value AS required FROM dbo.items')
    with pytest.raises(ValueError, match='exists in candidate'): b.execute(request, config)


def test_raw_reference_fingerprint_tampering_is_still_rejected(tmp_path, monkeypatch):
    config, request, _ = fixture(tmp_path, monkeypatch,
        '/* candidate explanation */ SELECT TOP (2) value AS other FROM dbo.items')
    config['resources']['logical']['query_sha256'] = '0' * 64
    with pytest.raises(ValueError, match='frozen audited'): b.execute(request, config)
