"""Synthetic pinned source-view scopes; no model, transport or business rows."""
from copy import deepcopy
import hashlib
import importlib.util
import json

import pytest

from report_agent.evidence.index import EvidenceRecord, NormalizedEvidenceIndex


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()


@pytest.fixture
def source_scope(tmp_path):
    target = {'database':'SyntheticWarehouse', 'endpoint':'synthetic-endpoint'}
    tables = {'A':['ID','BID'], 'B':['ID'], 'Mid':['ID'], 'AB':['ID'], 'Noise':['ID']}
    definitions = {
        'Mid':'CREATE VIEW dbo.Mid AS SELECT a.ID FROM dbo.A a JOIN dbo.B b ON a.BID=b.ID',
        'AB':'CREATE VIEW dbo.AB AS SELECT m.ID FROM dbo.Mid m',
    }
    root = tmp_path
    state = {'root':root, 'target':target, 'tables':tables, 'definitions':definitions,
        'source_sha256':sha(b'synthetic-original-cpt'), 'report_id':'synthetic-report',
        'dataset_ids':['dataset-001','dataset-002']}

    def rebuild(*, module_types=None, object_types=None, bindings=False):
        source_hash = sha(encode(state['tables']))
        records = []
        kinds = {}
        ordinals = {}
        for name, columns in state['tables'].items():
            table_ref = 'schema:u9:table:dbo.'+name
            kinds[table_ref] = (object_types or {}).get(name, 'view' if name in state['definitions'] else 'table')
            records.append(EvidenceRecord(table_ref, 'u9', 'dbo.'+name, name, '', (), (), source_hash))
            for number, name_column in enumerate(columns, 1):
                ref = 'schema:u9:column:dbo.'+name+'.'+name_column
                records.append(EvidenceRecord(ref, 'u9', name_column, name_column+' (bigint)', table_ref,
                    (), (table_ref,), source_hash))
                ordinals[ref] = number
        config = {'origin':'live-u9-catalog', 'live_schema_hash':source_hash,
            'object_types':kinds, 'column_ordinals':ordinals}
        if bindings:
            config['physical_namespace_bindings'] = [
                {'alias':name, 'server':'ExistingLink', 'resource':{
                    'database':target['database'], 'schema':'dbo', 'table':name,
                    'source_sha256':source_hash, 'provenance':'synthetic measured namespace',
                    'columns':[{'name':column, 'type':'bigint'} for column in columns]}}
                for name, columns in state['tables'].items()]
        state['index'] = NormalizedEvidenceIndex(1, tuple(records), {'u9':source_hash}, config)
        specs = []
        for name, definition in state['definitions'].items():
            capture = {'state':'measured', 'database':target['database'], 'schema':'dbo', 'name':name,
                'object_type':(module_types or {}).get(name,'V'), 'definition':definition,
                'definition_bytes':len(definition.encode('utf-16-le')),
                'definition_sha256':sha(definition.encode('utf-16-le')),
                'identity':{'connected':True, 'database':'Gateway', 'metadata_database':target['database'],
                    'endpoint':target['endpoint']}, 'query_sha256':sha(b'fixed-sys-query'),
                'definition_executed':False, 'database_modified':False,
                'verification_scope':'metadata only; no business approval'}
            filename = name+'.json'
            (root/filename).write_bytes(encode(capture))
            specs.append({'capture_file':filename, 'capture_sha256':sha((root/filename).read_bytes()),
                'definition_sha256':capture['definition_sha256'], 'schema':'dbo', 'name':name,
                'object_type':capture['object_type']})
        manifest = {'version':1, 'origin':'readonly-sys-module-capture', 'target_identity':target,
            'definition_executed':False, 'business_rows_read':False, 'database_modified':False, 'modules':specs}
        (root/'modules.json').write_bytes(encode(manifest))
        state['module_config'] = {'manifest_file':'modules.json', 'manifest_sha256':sha((root/'modules.json').read_bytes()),
            'target_identity':target}
        state['scope'] = {'version':1, 'report_id':state['report_id'], 'source_sha256':state['source_sha256'],
            'index_hash':state['index'].index_hash, 'datasets':{'dataset-001':{
                'views':['dbo.AB'], 'tables':['dbo.A','dbo.B','dbo.Mid','dbo.AB']}}}
        freeze()

    def freeze():
        (root/'scope.json').write_bytes(encode(state['scope']))
        state['config'] = {'file':'scope.json', 'sha256':sha((root/'scope.json').read_bytes())}

    state['rebuild'] = rebuild
    state['freeze'] = freeze
    rebuild()
    return state


def load(state, **changes):
    assert importlib.util.find_spec('report_agent.migration.source_view_scope'), 'Pinned source-view scope implementation is missing'
    from report_agent.migration.source_view_scope import load_source_view_scope
    args = {'module_config':state['module_config'], 'index':state['index'],
        'source_sha256':state['source_sha256'], 'report_id':state['report_id'], 'dataset_ids':state['dataset_ids']}
    args.update(changes)
    return load_source_view_scope(state['config'], state['root'], **args)


def assert_pending(result, reason=None):
    assert result['summary']['datasets']['dataset-001']['state'] == 'pending'
    assert 'dataset-001' not in result['required_tables']
    assert result['errors']['dataset-001']
    if reason:
        assert reason in result['errors']['dataset-001'] or any(reason in r['reason_code'] for r in result['metadata_requests'])
    assert all(row['owner']=='framework_manager' and row['requires_company_answer'] is False for row in result['metadata_requests'])


def test_disabled_scope_has_no_effect_or_io():
    assert importlib.util.find_spec('report_agent.migration.source_view_scope'), 'Pinned source-view scope implementation is missing'
    from report_agent.migration.source_view_scope import load_source_view_scope
    assert load_source_view_scope(None, 'nonexistent', module_config=None, index=None,
        source_sha256='unused', report_id='unused', dataset_ids=[]) is None


def test_recursive_view_closure_includes_root_and_complete_families_without_changing_inputs(source_scope):
    before = {p.name:sha(p.read_bytes()) for p in source_scope['root'].iterdir() if p.is_file()}
    result = load(source_scope)
    expected = {'schema:u9:table:dbo.'+name for name in ['AB','Mid','A','B']}
    assert set(result['required_tables']['dataset-001']) == expected
    assert result['summary']['datasets']['dataset-001']['state'] == 'ready'
    assert 'dataset-002' not in result['summary']['datasets']
    assert result['errors'] == {} and result['metadata_requests'] == []
    assert before == {p.name:sha(p.read_bytes()) for p in source_scope['root'].iterdir() if p.is_file()}
    assert source_scope['config']['sha256'] in json.dumps(result['fingerprints'])
    assert source_scope['module_config']['manifest_sha256'] in json.dumps(result['fingerprints'])
    assert source_scope['source_sha256'] in json.dumps(result['fingerprints'])


def test_captured_view_charindex_keeps_physical_column_dependency_visible(source_scope):
    source_scope['definitions']['AB'] = "CREATE VIEW dbo.AB AS SELECT m.ID FROM dbo.Mid m WHERE CHARINDEX(N'-', CONVERT(nvarchar(30),m.ID),1)>0"
    source_scope['rebuild']()
    result = load(source_scope)
    assert result['summary']['datasets']['dataset-001']['state'] == 'ready'
    assert result['metadata_requests'] == []
    assert set(result['required_tables']['dataset-001']) == {'schema:u9:table:dbo.'+name for name in ['A','B','Mid','AB']}


def test_view_charindex_fourth_argument_cannot_be_erased_to_hide_missing_dependency(source_scope):
    source_scope['definitions']['AB'] = "CREATE VIEW dbo.AB AS SELECT m.ID FROM dbo.Mid m WHERE CHARINDEX(N'-',CONVERT(nvarchar(30),m.ID),1,m.Missing)>0"
    source_scope['rebuild']()
    assert_pending(load(source_scope), 'unsupported_definition')


@pytest.mark.parametrize('change', ['scope_sha','source','report','index','dataset','shape','duplicate_keys'])
def test_frozen_identity_or_malformed_scope_is_hard_rejected(source_scope, change):
    state = source_scope
    if change == 'scope_sha': state['config']['sha256'] = '0'*64
    elif change == 'source': state['scope']['source_sha256'] = '0'*64
    elif change == 'report': state['scope']['report_id'] = 'another'
    elif change == 'index': state['scope']['index_hash'] = '0'*64
    elif change == 'dataset': state['scope']['datasets']['dataset-unknown'] = state['scope']['datasets']['dataset-001']
    elif change == 'shape': state['scope']['unsafe_extra'] = True
    elif change == 'duplicate_keys':
        raw = encode(state['scope']).replace(b'"version":1', b'"version":1,"version":1')
        (state['root']/'scope.json').write_bytes(raw); state['config']['sha256']=sha(raw)
    if change not in {'scope_sha','duplicate_keys'}: state['freeze']()
    with pytest.raises(ValueError): load(state)


@pytest.mark.parametrize('change', ['manifest_sha','capture_sha','definition_sha','header','identity'])
def test_module_capture_sha_definition_header_and_target_are_strict(source_scope, change):
    state = source_scope
    if change == 'manifest_sha': state['module_config']['manifest_sha256'] = '0'*64
    else:
        path = state['root']/'AB.json'; capture=json.loads(path.read_bytes())
        if change == 'capture_sha': path.write_bytes(path.read_bytes()+b' ')
        else:
            if change == 'definition_sha': capture['definition_sha256']='0'*64
            elif change == 'identity': capture['identity']['endpoint']='other-endpoint'
            elif change == 'header':
                capture['definition']=capture['definition'].replace('dbo.AB AS', 'dbo.Other AS')
                capture['definition_bytes']=len(capture['definition'].encode('utf-16-le'))
                capture['definition_sha256']=sha(capture['definition'].encode('utf-16-le'))
            path.write_bytes(encode(capture))
            manifest=json.loads((state['root']/'modules.json').read_bytes())
            spec=next(row for row in manifest['modules'] if row['name']=='AB')
            spec.update(capture_sha256=sha(path.read_bytes()),definition_sha256=capture['definition_sha256'])
            (state['root']/'modules.json').write_bytes(encode(manifest))
            state['module_config']['manifest_sha256']=sha((state['root']/'modules.json').read_bytes())
    if change == 'header':
        assert_pending(load(state))
    else:
        with pytest.raises(ValueError): load(state)


@pytest.mark.parametrize('tables', [['dbo.A','dbo.Mid','dbo.AB'], ['dbo.A','dbo.B','dbo.Mid','dbo.AB','dbo.Noise']])
def test_administrator_tables_must_equal_the_actual_view_closure(source_scope, tables):
    source_scope['scope']['datasets']['dataset-001']['tables'] = tables
    source_scope['freeze']()
    assert_pending(load(source_scope))


@pytest.mark.parametrize('definition', [
    'CREATE VIEW dbo.AB AS SELECT x.ID FROM OtherDb.dbo.A x',
    "CREATE VIEW dbo.AB AS SELECT x.ID FROM OPENQUERY(Remote, 'SELECT ID FROM dbo.A') x",
    'CREATE VIEW dbo.AB AS SELECT x.ID FROM dbo.UnknownObject x',
    'CREATE PROCEDURE dbo.AB AS SELECT a.ID FROM dbo.A a',
    'invalid definition',
])
def test_unsupported_dynamic_cross_database_or_unknown_dependencies_are_pending(source_scope, definition):
    source_scope['definitions']['AB'] = definition
    source_scope['rebuild']()
    assert_pending(load(source_scope))


def test_procedure_partial_ast_cannot_be_a_complete_view_root(source_scope):
    source_scope['rebuild'](module_types={'AB':'P'})
    assert_pending(load(source_scope))


def test_cycles_are_pending_without_claiming_dependency_completeness(source_scope):
    source_scope['definitions']['Mid'] = 'CREATE VIEW dbo.Mid AS SELECT a.ID FROM dbo.AB a'
    source_scope['rebuild']()
    assert_pending(load(source_scope), 'cycle')


def test_missing_view_definition_requests_source_metadata(source_scope):
    source_scope['definitions'].pop('Mid')
    source_scope['rebuild'](object_types={'Mid':'view'})
    result=load(source_scope)
    assert_pending(result)
    assert any(r.get('table_ref')=='schema:u9:table:dbo.Mid' for r in result['metadata_requests'])


def test_missing_full_table_metadata_requests_the_exact_family(source_scope):
    source_scope['tables'].pop('B')
    source_scope['rebuild']()
    result=load(source_scope)
    assert_pending(result)
    assert any(r.get('table_ref')=='schema:u9:table:dbo.B' for r in result['metadata_requests'])


def test_unknown_referenced_column_is_requested_not_authorized(source_scope):
    source_scope['definitions']['AB']='CREATE VIEW dbo.AB AS SELECT m.Uncaptured AS ID FROM dbo.Mid m'
    source_scope['rebuild']()
    result=load(source_scope)
    assert_pending(result)
    assert any(r.get('column_ref')=='schema:u9:column:dbo.Mid.Uncaptured' for r in result['metadata_requests'])


def test_budget_rejects_whole_closure_without_dropping_fields(source_scope):
    assert_pending(load(source_scope, table_budget=3))
    assert_pending(load(source_scope, max_schema_records=8))


def test_namespace_binding_closure_matches_frozen_target_and_full_columns(source_scope):
    source_scope['rebuild'](bindings=True)
    assert load(source_scope)['summary']['datasets']['dataset-001']['state']=='ready'
    config=deepcopy(source_scope['index'].config)
    config['physical_namespace_bindings'][0]['resource']['database']='AnotherDatabase'
    old=source_scope['index']
    source_scope['index']=NormalizedEvidenceIndex(old.version,old.records,old.source_hashes,config)
    source_scope['scope']['index_hash']=source_scope['index'].index_hash
    source_scope['freeze']()
    assert_pending(load(source_scope))


def test_ctes_and_derived_relations_do_not_become_invented_physical_tables(source_scope):
    source_scope['definitions']['AB']='CREATE VIEW dbo.AB AS WITH c AS (SELECT m.ID FROM dbo.Mid m) SELECT c.ID FROM c'
    source_scope['rebuild']()
    result=load(source_scope)
    assert result['summary']['datasets']['dataset-001']['state']=='ready'
    assert set(result['required_tables']['dataset-001'])=={'schema:u9:table:dbo.'+n for n in ['AB','Mid','A','B']}


@pytest.mark.parametrize('definition', [
    'CREATE VIEW dbo.AB AS SELECT m.Uncaptured AS ID FROM (SELECT a.ID FROM dbo.A a) m',
    'CREATE VIEW dbo.AB AS WITH c AS (SELECT a.ID FROM dbo.A a) SELECT c.Uncaptured AS ID FROM c',
])
def test_unknown_derived_output_cannot_hide_a_missing_reference(source_scope, definition):
    source_scope['definitions']['AB']=definition
    source_scope['rebuild']()
    source_scope['scope']['datasets']['dataset-001']['tables']=['dbo.A','dbo.AB']
    source_scope['freeze']()
    assert_pending(load(source_scope))


def test_module_type_cannot_disagree_with_frozen_catalog_object_type(source_scope):
    source_scope['rebuild'](object_types={'AB':'table'})
    assert_pending(load(source_scope))


def test_namespace_route_requires_an_explicit_valid_server_value(source_scope):
    source_scope['rebuild'](bindings=True)
    config=deepcopy(source_scope['index'].config)
    config['physical_namespace_bindings'][0]['server']={'untrusted':'not-an-identifier'}
    old=source_scope['index']
    source_scope['index']=NormalizedEvidenceIndex(old.version,old.records,old.source_hashes,config)
    source_scope['scope']['index_hash']=source_scope['index'].index_hash
    source_scope['freeze']()
    assert_pending(load(source_scope))


def test_namespace_cannot_rebind_a_dependency_to_a_same_shaped_different_table(source_scope):
    source_scope['rebuild'](bindings=True)
    config=deepcopy(source_scope['index'].config)
    config['physical_namespace_bindings'][0]['resource']['table']='OtherSameShape'
    old=source_scope['index']
    source_scope['index']=NormalizedEvidenceIndex(old.version,old.records,old.source_hashes,config)
    source_scope['scope']['index_hash']=source_scope['index'].index_hash
    source_scope['freeze']()
    assert_pending(load(source_scope))


def test_root_view_requires_a_captured_view_catalog_type(source_scope):
    config=deepcopy(source_scope['index'].config)
    config['object_types'].pop('schema:u9:table:dbo.AB')
    old=source_scope['index']
    source_scope['index']=NormalizedEvidenceIndex(old.version,old.records,old.source_hashes,config)
    source_scope['scope']['index_hash']=source_scope['index'].index_hash
    source_scope['freeze']()
    assert_pending(load(source_scope))


def test_explicit_view_output_missing_from_its_full_metadata_stays_pending(source_scope):
    source_scope['tables']['AB']=['OtherOutput']
    source_scope['rebuild']()
    result=load(source_scope)
    assert_pending(result)
    assert any(row.get('column_ref')=='schema:u9:column:dbo.AB.ID' for row in result['metadata_requests'])


def test_explicit_view_header_column_list_is_not_reinterpreted_as_a_projection_mapping(source_scope):
    source_scope['definitions']['AB']='CREATE VIEW dbo.AB (ID) AS SELECT m.ID FROM dbo.Mid m'
    source_scope['rebuild']()
    assert_pending(load(source_scope))


@pytest.mark.parametrize('missing', ['scope.json','modules.json','AB.json'])
def test_missing_inputs_raise_only_availability_errors_for_the_generation_wrapper(source_scope, missing):
    (source_scope['root']/missing).unlink()
    with pytest.raises(OSError): load(source_scope)


def test_missing_capture_with_an_escape_path_remains_a_hard_validation_error(source_scope):
    path=source_scope['root']/'modules.json'
    manifest=json.loads(path.read_bytes())
    manifest['modules'][0]['capture_file']='../missing-capture.json'
    path.write_bytes(encode(manifest))
    source_scope['module_config']['manifest_sha256']=sha(path.read_bytes())
    with pytest.raises(ValueError): load(source_scope)


def test_capture_symlink_remains_a_hard_validation_error(source_scope):
    link=source_scope['root']/'linked-capture.json'
    try: link.symlink_to(source_scope['root']/'AB.json')
    except OSError: pytest.skip('Host does not allow synthetic symlink creation')
    path=source_scope['root']/'modules.json'
    manifest=json.loads(path.read_bytes())
    next(row for row in manifest['modules'] if row['name']=='AB')['capture_file']=link.name
    path.write_bytes(encode(manifest))
    source_scope['module_config']['manifest_sha256']=sha(path.read_bytes())
    with pytest.raises(ValueError): load(source_scope)
