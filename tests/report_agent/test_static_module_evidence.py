"""Synthetic-only offline module evidence; no transport or model fixture."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from report_agent.evidence.index import EvidenceRecord, NormalizedEvidenceIndex
from report_agent.evidence.schema_scope import model_record_catalog


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()


def catalog(tables=None):
    tables = tables or {'A': ['ID', 'BID'], 'B': ['ID'], 'AB': ['ID']}
    source = digest(b'synthetic-catalog')
    records = []
    for table, columns in tables.items():
        owner = 'schema:u9:table:dbo.'+table
        records.append(EvidenceRecord(owner, 'u9', 'dbo.'+table, table, '', (), (), source))
        for name in columns:
            records.append(EvidenceRecord('schema:u9:column:dbo.'+table+'.'+name,
                'u9', name, name, owner, (), (owner,), source))
    index = NormalizedEvidenceIndex(1, tuple(records), {'u9': source},
        {'origin': 'live-u9-catalog', 'live_schema_hash': source})
    refs = tuple(row.ref_id for row in index.records)
    return model_record_catalog(index, refs), refs, source


def fixture(tmp_path, definition=None, object_type='V'):
    definition = definition or "CREATE VIEW dbo.AB AS SELECT a.ID FROM dbo.A a JOIN dbo.B b ON a.BID=b.ID WHERE b.ID=927315 AND N'PRIVATE_LITERAL'<>N''"
    capture = {'state': 'measured', 'database': 'SyntheticWarehouse', 'schema': 'dbo',
        'name': 'AB', 'object_type': object_type, 'definition': definition,
        'definition_bytes': len(definition.encode('utf-16-le')),
        'definition_sha256': digest(definition.encode('utf-16-le')),
        'identity': {'connected': True, 'database': 'ActualDefault',
            'metadata_database': 'SyntheticWarehouse', 'endpoint': 'synthetic-endpoint'},
        'query_sha256': digest(b'fixed-sys-query'), 'definition_executed': False,
        'database_modified': False,
        'verification_scope': 'definition visibility only; not semantics or dependency completeness'}
    capture_file = tmp_path/'capture.json'
    capture_file.write_bytes(encode(capture))
    manifest = {'version': 1, 'origin': 'readonly-sys-module-capture',
        'target_identity': {'database': 'SyntheticWarehouse', 'endpoint': 'synthetic-endpoint'},
        'definition_executed': False, 'business_rows_read': False, 'database_modified': False,
        'modules': [{'capture_file': 'capture.json', 'capture_sha256': digest(capture_file.read_bytes()),
            'definition_sha256': capture['definition_sha256'], 'schema': 'dbo', 'name': 'AB',
            'object_type': object_type}]}
    manifest_file = tmp_path/'manifest.json'
    manifest_file.write_bytes(encode(manifest))
    return manifest_file, manifest, capture


def prepare(path, **kwargs):
    from report_agent.evidence.static_modules import prepare_static_module_evidence
    records, refs, source = catalog()
    args = dict(expected_manifest_sha256=digest(path.read_bytes()), record_catalog=records,
        selected_schema_refs=refs, source_catalog_hash=source,
        target_identity={'database': 'SyntheticWarehouse', 'endpoint': 'synthetic-endpoint'})
    args.update(kwargs)
    return prepare_static_module_evidence(path, **args)


def rewrite(path, value):
    path.write_bytes(encode(value))


def test_returns_closed_structural_facts_without_literals_or_sql(tmp_path):
    path, _, _ = fixture(tmp_path)
    result = prepare(path)
    kinds = {fact['kind'] for fact in result['facts']}
    assert {'dependency', 'field_projection', 'column_equality'} <= kinds
    wire = encode(result).decode()
    for private in ('PRIVATE_LITERAL', '927315', 'CREATE VIEW', 'SELECT ', 'synthetic-endpoint', 'ActualDefault'):
        assert private not in wire
    assert result['business_verified'] is False and result['definition_executed'] is False
    records, refs, source = catalog()
    assert all(set(fact['schema_refs']) <= set(refs) for fact in result['facts'])
    assert result['source_catalog_hash'] == source
    assert result['structure_record_count'] == len(refs)+len(result['facts'])
    assert result['modules'][0]['literal_values_withheld'] is True


def test_citable_ids_are_typed_static_support_without_authorizing_physical_identifiers(tmp_path):
    from report_agent.evidence.static_modules import validated_static_module_refs
    path, _, _ = fixture(tmp_path)
    bundle = prepare(path)
    records, refs, source = catalog()
    ids = validated_static_module_refs(bundle, record_catalog=records,
        selected_schema_refs=refs, source_catalog_hash=source)
    assert ids == {fact['fact_id'] for fact in bundle['facts']}
    assert all(value.startswith('static-module-fact:') for value in ids)
    assert not ids & set(refs)


@pytest.mark.parametrize('mutation', ['manifest_hash', 'capture_hash', 'definition_hash', 'definition_size',
    'executed', 'modified', 'identity', 'object_identity', 'secret_key', 'reference_origin', 'evaluator_origin'])
def test_rejects_untrusted_capture_before_model_boundary(tmp_path, mutation):
    path, manifest, capture = fixture(tmp_path)
    kwargs = {}
    if mutation == 'manifest_hash':
        kwargs['expected_manifest_sha256'] = '0'*64
    elif mutation == 'capture_hash':
        manifest['modules'][0]['capture_sha256'] = '0'*64
    elif mutation == 'definition_hash':
        capture['definition_sha256'] = '0'*64
    elif mutation == 'definition_size':
        capture['definition_bytes'] += 2
    elif mutation == 'executed':
        capture['definition_executed'] = True
    elif mutation == 'modified':
        capture['database_modified'] = True
    elif mutation == 'identity':
        capture['identity']['endpoint'] = 'other'
    elif mutation == 'object_identity':
        capture['name'] = 'Other'
    elif mutation == 'secret_key':
        capture['password'] = 'DO_NOT_RETURN'
    else:
        manifest['origin'] = mutation.removesuffix('_origin')
    if mutation in {'definition_hash', 'definition_size', 'executed', 'modified', 'identity', 'object_identity', 'secret_key'}:
        rewrite(tmp_path/'capture.json', capture)
        manifest['modules'][0]['capture_sha256'] = digest((tmp_path/'capture.json').read_bytes())
    rewrite(path, manifest)
    with pytest.raises(ValueError):
        prepare(path, **kwargs)


@pytest.mark.parametrize('relative', ['../capture.json', '/capture.json', 'C:/private/capture.json', 'nested/../../capture.json'])
def test_rejects_escape_paths(tmp_path, relative):
    path, manifest, _ = fixture(tmp_path)
    manifest['modules'][0]['capture_file'] = relative
    rewrite(path, manifest)
    with pytest.raises(ValueError):
        prepare(path)


def test_rejects_symlink_capture_escape(tmp_path):
    path, manifest, _ = fixture(tmp_path)
    link = tmp_path/'alias.json'
    try:
        link.symlink_to(tmp_path/'capture.json')
    except OSError:
        pytest.skip('Host cannot create a symlink')
    manifest['modules'][0]['capture_file'] = link.name
    rewrite(path, manifest)
    with pytest.raises(ValueError):
        prepare(path)


def test_outside_columns_are_pending_without_leaking_or_registering_them(tmp_path):
    path, _, _ = fixture(tmp_path, 'CREATE VIEW dbo.AB AS SELECT x.SecretField FROM dbo.OutsideScope x')
    result = prepare(path)
    assert result['state'] == 'partial'
    assert 'outside_selected_schema' in result['modules'][0]['pending_reasons']
    assert not result['facts']
    assert 'OutsideScope' not in encode(result).decode() and 'SecretField' not in encode(result).decode()


@pytest.mark.parametrize('definition,kind', [
    ("CREATE PROCEDURE dbo.AB AS EXEC(N'PRIVATE_DYNAMIC_SECRET')", 'P'),
    ('unrecognized synthetic nonsense PRIVATE_PARSE_SECRET', 'V')])
def test_command_or_unparsed_definition_stays_partial_without_raw_body(tmp_path, definition, kind, caplog):
    path, _, _ = fixture(tmp_path, definition, kind)
    result = prepare(path)
    assert result['state'] == 'partial'
    assert result['modules'][0]['pending_reasons']
    assert not result['dependency_completeness_verified']
    assert 'PRIVATE_' not in encode(result).decode() and 'PRIVATE_' not in caplog.text


def test_direct_column_equality_does_not_claim_filter_or_cardinality_equivalence(tmp_path):
    path, _, _ = fixture(tmp_path)
    result = prepare(path)
    equality = next(f for f in result['facts'] if f['kind'] == 'column_equality')
    assert equality['context_has_withheld_literals'] is True
    assert equality['business_verified'] is False
    assert result['live_cardinality_verified'] is False


def test_incomplete_selected_schema_is_rejected_not_truncated(tmp_path):
    path, _, _ = fixture(tmp_path)
    records, refs, _ = catalog()
    short = tuple(r for r in refs if not r.endswith('.BID'))
    with pytest.raises(ValueError, match='complete|truncat'):
        prepare(path, record_catalog=records, selected_schema_refs=short)


@pytest.mark.parametrize('limit', ['tables', 'records', 'facts', 'bytes', 'modules'])
def test_budget_is_rejected_instead_of_silently_dropping_columns_or_facts(tmp_path, limit):
    path, manifest, _ = fixture(tmp_path)
    kwargs = {}
    if limit == 'tables':
        kwargs['table_budget'] = 2
    elif limit == 'records':
        kwargs['max_schema_records'] = len(catalog()[1])
    elif limit == 'facts':
        kwargs['max_facts'] = 1
    elif limit == 'bytes':
        kwargs['max_output_bytes'] = 100
    else:
        manifest['modules'] *= 21
        rewrite(path, manifest)
    with pytest.raises(ValueError):
        prepare(path, **kwargs)


@pytest.mark.parametrize('mutation', ['payload', 'source', 'refs', 'secret'])
def test_support_validator_rejects_bundle_tampering(tmp_path, mutation):
    from report_agent.evidence.static_modules import validated_static_module_refs
    path, _, _ = fixture(tmp_path)
    bundle = deepcopy(prepare(path))
    records, refs, source = catalog()
    if mutation == 'payload':
        bundle['facts'][0]['kind'] = 'human_guidance'
    elif mutation == 'source':
        source = '0'*64
    elif mutation == 'refs':
        refs = tuple(r for r in refs if not r.endswith('.BID'))
    else:
        bundle['password'] = 'PRIVATE'
    with pytest.raises(ValueError):
        validated_static_module_refs(bundle, record_catalog=records,
            selected_schema_refs=refs, source_catalog_hash=source)


def test_preparation_does_not_write_captures_or_construct_a_transport(tmp_path, monkeypatch):
    path, _, _ = fixture(tmp_path)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    monkeypatch.setattr('report_agent.connectors.registered_native.RegisteredNativeReadonlyTransport.__init__',
        lambda *a, **k: pytest.fail('offline evidence must never construct a transport'))
    prepare(path)
    assert before == {p.name: p.read_bytes() for p in tmp_path.iterdir()}


def test_nested_select_is_not_mislabeled_as_the_view_outer_projection(tmp_path):
    definition = 'CREATE VIEW dbo.AB AS SELECT x.BID AS ID FROM (SELECT a.ID,a.BID FROM dbo.A a) x'
    path, _, _ = fixture(tmp_path, definition)
    bundle = prepare(path)
    assert not [f for f in bundle['facts'] if f['kind'] == 'field_projection']
    assert bundle['state'] == 'partial'


def test_stale_create_name_cannot_prove_current_view_output_lineage(tmp_path):
    path, _, _ = fixture(tmp_path, 'CREATE VIEW dbo.OldName AS SELECT a.ID FROM dbo.A a')
    bundle = prepare(path)
    assert not [f for f in bundle['facts'] if f['kind'] == 'field_projection']
    assert 'module_header_identity_mismatch' in bundle['modules'][0]['pending_reasons']


@pytest.mark.parametrize('mutation', ['pending_body', 'pending_type', 'parse_state', 'state', 'fact_shape'])
def test_rehashed_bundle_cannot_smuggle_body_or_invalid_structure(tmp_path, mutation):
    from report_agent.evidence.static_modules import validated_static_module_refs
    path, _, _ = fixture(tmp_path)
    bundle = prepare(path)
    if mutation == 'pending_body':
        bundle['modules'][0]['pending_reasons'] = ['SELECT PRIVATE_BODY']
    elif mutation == 'pending_type':
        bundle['modules'][0]['pending_reasons'] = 'PRIVATE_BODY'
    elif mutation == 'parse_state':
        bundle['modules'][0]['parse_state'] = 'approved'
    elif mutation == 'state':
        bundle['state'] = 'partial' if bundle['state'] == 'structural_only' else 'structural_only'
    else:
        fact = next(f for f in bundle['facts'] if f['kind'] == 'dependency')
        fact['schema_refs'] = ['schema:u9:column:dbo.A.ID']
        old = fact['fact_id']
        fact['fact_id'] = 'static-module-fact:'+digest(encode({k: v for k, v in fact.items() if k != 'fact_id'}))
        for module in bundle['modules']:
            module['fact_ids'] = sorted(fact['fact_id'] if value == old else value for value in module['fact_ids'])
    bundle['bundle_sha256'] = digest(encode({k: v for k, v in bundle.items() if k != 'bundle_sha256'}))
    records, refs, source = catalog()
    with pytest.raises(ValueError):
        validated_static_module_refs(bundle, record_catalog=records,
            selected_schema_refs=refs, source_catalog_hash=source)


def project(bundle, **kwargs):
    from report_agent.evidence.static_modules import project_static_module_evidence
    records, refs, source = catalog()
    args = dict(record_catalog=records, original_schema_refs=refs,
        selected_schema_refs=tuple(ref for ref in refs if '.B.' not in ref and not ref.endswith(':dbo.B')),
        source_catalog_hash=source)
    args.update(kwargs)
    return project_static_module_evidence(bundle, **args)


def test_projection_keeps_only_wholly_selected_facts_and_marks_dropped_context_pending(tmp_path):
    from report_agent.evidence.static_modules import validated_static_module_refs
    path, _, _ = fixture(tmp_path)
    original = prepare(path)
    result = project(original)
    records, refs, source = catalog()
    selected = tuple(ref for ref in refs if '.B.' not in ref and not ref.endswith(':dbo.B'))
    assert result['facts'] and all(set(f['schema_refs']) <= set(selected) for f in result['facts'])
    assert {f['fact_id'] for f in result['facts']} < {f['fact_id'] for f in original['facts']}
    assert 'outside_selected_schema' in result['modules'][0]['pending_reasons']
    assert result['modules'][0]['parse_state'] == result['state'] == 'partial'
    assert result['structure_record_count'] == len(selected)+len(result['facts'])
    assert result['complete_schema_record_count'] == len(selected) and result['selected_table_count'] == 2
    assert validated_static_module_refs(result, record_catalog=records,
        selected_schema_refs=selected, source_catalog_hash=source) == {f['fact_id'] for f in result['facts']}


def test_projection_deep_copies_nested_data_and_preserves_original(tmp_path):
    path, _, _ = fixture(tmp_path)
    original = prepare(path)
    frozen = deepcopy(original)
    result = project(original)
    result['facts'][0]['schema_refs'].append('synthetic-mutation')
    result['modules'][0]['pending_reasons'].append('synthetic-mutation')
    assert original == frozen


def test_identity_projection_preserves_bundle_and_fact_identities(tmp_path):
    path, _, _ = fixture(tmp_path)
    original = prepare(path)
    result = project(original, selected_schema_refs=catalog()[1])
    assert result == original and result is not original


def test_projection_rejects_expansion_even_when_new_refs_exist_in_the_formal_catalog(tmp_path):
    path, _, _ = fixture(tmp_path)
    original = prepare(path)
    records, refs, source = catalog({'A': ['ID', 'BID'], 'B': ['ID'], 'AB': ['ID'], 'Extra': ['ID']})
    with pytest.raises(ValueError, match='subset|expand'):
        project(original, record_catalog=records, selected_schema_refs=refs, source_catalog_hash=source)


def test_projection_rejects_incomplete_selected_table_instead_of_restoring_a_dropped_column(tmp_path):
    path, _, _ = fixture(tmp_path)
    original = prepare(path)
    selected = tuple(ref for ref in catalog()[1] if not ref.endswith('.BID'))
    with pytest.raises(ValueError, match='complete|truncat'):
        project(original, selected_schema_refs=selected)


def test_projection_validates_original_bundle_before_shrinking_away_tampered_fact(tmp_path):
    path, _, _ = fixture(tmp_path)
    original = prepare(path)
    fact = next(f for f in original['facts'] if any(ref.endswith(':dbo.B') for ref in f['schema_refs']))
    fact['kind'] = 'human_guidance'
    with pytest.raises(ValueError):
        project(original)


def test_projection_with_no_remaining_facts_keeps_pending_module_and_does_not_create_evidence(tmp_path):
    path, _, _ = fixture(tmp_path, 'CREATE VIEW dbo.AB AS SELECT b.ID FROM dbo.B b')
    original = prepare(path)
    selected = tuple(ref for ref in catalog()[1] if '.A.' in ref or ref.endswith(':dbo.A'))
    result = project(original, selected_schema_refs=selected)
    assert result['facts'] == [] and result['modules'][0]['fact_ids'] == []
    assert result['modules'][0]['parse_state'] == 'partial'
    assert result['modules'][0]['pending_reasons'] == ['outside_selected_schema']
    assert result['definition_executed'] is False and result['business_verified'] is False


def test_join_nested_select_alias_is_not_resolved_against_outer_scope(tmp_path):
    definition = ('CREATE VIEW dbo.AB AS SELECT a.ID FROM dbo.A a JOIN dbo.B b ON '
        'EXISTS(SELECT 1 FROM dbo.C a WHERE a.ID=b.ID)')
    path, _, _ = fixture(tmp_path, definition)
    records, refs, source = catalog({'A': ['ID', 'BID'], 'B': ['ID'], 'AB': ['ID'], 'C': ['ID']})
    result = prepare(path, record_catalog=records, selected_schema_refs=refs, source_catalog_hash=source)
    assert not [f for f in result['facts'] if f['kind'] == 'column_equality']
    assert 'nested_join_scope_withheld' in result['modules'][0]['pending_reasons']
    assert result['state'] == 'partial'
