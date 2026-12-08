"""Synthetic offline evidence contracts; no enterprise/model/service access."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import importlib.util
import json
import sqlite3

import pytest

from core.semantics.validation import canonical_json, fingerprint


def repository(path, **kwargs):
    assert importlib.util.find_spec('core.semantics.definitions') is not None, 'Business definition adoption is not implemented'
    from core.semantics.definitions import BusinessDefinitionRepository
    return BusinessDefinitionRepository(path, **kwargs)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2).encode('utf8')


def observation(**changes):
    payload = dict(audience='finance', reviewer='Original reviewer', overall='待确认',
        notes='Keep negative amounts; missing amounts remain missing.',
        question_id='amount-policy', question_revision='d'*64)
    payload.update(changes.pop('payload', {}))
    original = dict(id=1, cpt_sha256='b'*64, payload=json.dumps(payload, ensure_ascii=False))
    archive = dict(format='evoquery.feedback-archive.v1', report_id='report-a',
        source_id='review-store', table='reviews', source_record_id=1,
        original=original, original_sha256=hashlib.sha256(encoded(original)).hexdigest())
    archive.update(changes.pop('archive', {}))
    value = dict(format='databoat.observation.v1', report_id='report-a', candidate_sha256='b'*64,
        parent_sha256='a'*64, feedback_ref='review-store:reviews:1',
        source_sha256=hashlib.sha256(encoded(archive)).hexdigest(),
        original_record=archive, status='observed', automatic_approval=False)
    value.update(changes)
    value['sha256'] = fingerprint(value)
    return value


def source_db(tmp_path, row=None):
    path = tmp_path/'knowledge.sqlite'
    row = row or observation()
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE knowledge_observations(sha256 TEXT PRIMARY KEY, record TEXT NOT NULL)')
        db.execute('INSERT INTO knowledge_observations VALUES(?,?)', (row['sha256'], canonical_json(row)))
        db.execute('CREATE TABLE confirmed_knowledge(entry_id TEXT, version INTEGER, payload TEXT, record TEXT)')
        db.execute('INSERT INTO confirmed_knowledge VALUES(?,?,?,?)', ('legacy', 1, '{ "old": true }', '{ "verdict": "pending" }'))
        db.execute('CREATE TABLE knowledge_uses(sha256 TEXT PRIMARY KEY,record TEXT)')
    return path, row


def bundle(row, **changes):
    rule = dict(entry_id='amount-definition', term='Canonical Amount', aliases=['Amount', '金额'],
        kind='term', concept_id='business.amount', domain='receivables', report_ids=['report-a'],
        scope=['business:amount', 'business:missing'], valid_from='2026-01-01', valid_until='2026-12-31',
        content={'definition': 'Keep negative amounts; missing amounts remain missing.'},
        technical_binding={'status': 'pending', 'physical_refs': []})
    rule.update(changes)
    payload = json.loads(row['original_record']['original']['payload'])
    return dict(format='databoat.confirmed-definitions.v1', authorization=dict(
        kind='owner_authorized_existing_confirmation', reference='owner-request-1',
        request_sha256='e'*64, curator='Curation operator'), decisions=[dict(rule=rule,
        confirmation='explicit_instruction', evidence=[dict(observation_sha256=row['sha256'],
        report_id=row['report_id'], candidate_sha256=row['candidate_sha256'],
        question_id=payload.get('question_id'), question_revision=payload.get('question_revision'),
        excerpts=['Keep negative amounts'])])])


def context(**changes):
    value = dict(report_ids=['report-a'], terms=['amount'], on_date='2026-06-01',
        scope=['business:amount', 'business:missing'])
    value.update(changes)
    return value


def snapshot(path):
    with sqlite3.connect(path) as db:
        tables = db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
        return {name: (sql, db.execute('SELECT * FROM "'+name+'" ORDER BY rowid').fetchall()) for name, sql in tables}


def test_dryrun_and_constructor_preserve_exact_database_without_schema_writes(tmp_path):
    path, row = source_db(tmp_path)
    before = snapshot(path)
    raw = path.read_bytes()
    repo = repository(path)
    result = repo.adopt(bundle(row))
    assert result['applied'] is False and result['added'] == 1 and result['existing'] == 0
    assert result['definition_reuse_approved'] is False
    assert repo.history('amount-definition') == []
    assert repo.retrieve(context(), record_use=False)['entries'] == []
    assert snapshot(path) == before and path.read_bytes() == raw
    missing = tmp_path/'missing.sqlite'
    repository(missing)
    assert not missing.exists()
    with pytest.raises(FileNotFoundError):
        repository(missing).adopt(bundle(row))
    assert not missing.exists()


def test_explicit_definition_adoption_keeps_original_review_and_physical_binding_separate(tmp_path):
    path, row = source_db(tmp_path)
    before = snapshot(path)
    repo = repository(path)
    result = repo.adopt(bundle(row), apply=True)
    assert (result['added'], result['existing'], result['applied']) == (1, 0, True)
    saved = result['entries'][0]
    assert saved['version'] == 1 and saved['status'] == 'approved'
    assert saved['definition_reuse_approved'] is True and result['definition_reuse_approved'] is True
    assert saved['technical_binding'] == {'status': 'pending', 'physical_refs': []}
    assert saved['business_approved'] is False and saved['physical_execution_approved'] is False
    assert not {'source_id', 'organization', 'schema_sha256', 'reviewer', 'role'} & saved.keys()
    assert saved['adoption']['authorization'] == bundle(row)['authorization']
    evidence = saved['evidence'][0]
    assert evidence['reviewer'] == 'Original reviewer' and evidence['role'] == 'finance'
    assert json.loads(evidence['observation_record_text']) == row
    assert repo.history(saved['entry_id']) == [saved]
    after = snapshot(path)
    assert set(after)-set(before) == {'knowledge_definitions', 'knowledge_definition_uses'}
    assert all(after[name] == value for name, value in before.items())
    assert repo.adopt(deepcopy(bundle(row)), apply=True)['added'] == 0
    assert snapshot(path) == after


@pytest.mark.parametrize('term', ['amount', ' AMOUNT ', 'Ａｍｏｕｎｔ', ' 金额 ', 'Canonical Amount'])
def test_retrieve_explicit_aliases_without_fuzzy_discovery(tmp_path, term):
    path, row = source_db(tmp_path)
    repo = repository(path)
    saved = repo.adopt(bundle(row), apply=True)['entries'][0]
    result = repo.retrieve(context(terms=[term]))
    assert result['entries'] == [saved] and result['conflicts'] == []
    assert result['context'] == context(terms=[term])
    receipt = result['receipt']
    assert receipt['entries'] == [{'entry_id': saved['entry_id'], 'version': 1, 'sha256': saved['sha256']}]
    assert receipt['context'] == result['context']
    assert receipt['input_sha256'] == fingerprint(result['context'])
    assert receipt['stage'] == 'retrieved' and receipt['consumer_invoked'] is False
    with sqlite3.connect(path) as db:
        assert json.loads(db.execute('SELECT record FROM knowledge_definition_uses').fetchone()[0]) == receipt


@pytest.mark.parametrize('changes', [dict(terms=['canonical amount']), dict(terms=['amount total']),
    dict(report_ids=['report-b']), dict(report_ids=['report-a', 'report-b']),
    dict(scope=['business:amount']), dict(on_date='2025-12-31'), dict(on_date='2027-01-01')])
def test_retrieval_keeps_report_date_and_complete_scope_gates(tmp_path, changes):
    path, row = source_db(tmp_path)
    repo = repository(path)
    repo.adopt(bundle(row), apply=True)
    result = repo.retrieve(context(**changes))
    assert result['entries'] == [] and result['receipt'] is None


@pytest.mark.parametrize('changes', [dict(reviewer=''), dict(reviewer='SYSTEM_TEST audit'),
    dict(audience='model'), dict(audience=None), dict(instruction_confirmed=False),
    dict(confirmation='question')])
def test_source_must_contain_real_human_explicit_instruction(tmp_path, changes):
    path, row = source_db(tmp_path, observation(payload=changes))
    before = snapshot(path)
    with pytest.raises(ValueError):
        repository(path).adopt(bundle(row), apply=True)
    assert snapshot(path) == before


@pytest.mark.parametrize('changes', [dict(format='legacy-guidance'),
    dict(archive={'source_id': 'synthetic-source'}), dict(archive={'format': 'unsupported'})])
def test_synthetic_legacy_and_unsupported_sources_are_rejected(tmp_path, changes):
    path, row = source_db(tmp_path, observation(**changes))
    with pytest.raises(ValueError):
        repository(path).adopt(bundle(row), apply=True)


@pytest.mark.parametrize('target', ['outer', 'original', 'archive'])
def test_all_three_source_fingerprints_are_verified(tmp_path, target):
    row = observation()
    if target == 'outer':
        row['status'] = 'tampered'
    elif target == 'original':
        row['original_record']['original']['payload'] += ' '
        row['source_sha256'] = hashlib.sha256(encoded(row['original_record'])).hexdigest()
        row['sha256'] = fingerprint({k: v for k, v in row.items() if k != 'sha256'})
    else:
        row['source_sha256'] = 'f'*64
        row['sha256'] = fingerprint({k: v for k, v in row.items() if k != 'sha256'})
    path, row = source_db(tmp_path, row)
    with pytest.raises(ValueError, match='fingerprint|SHA256'):
        repository(path).adopt(bundle(row), apply=True)


@pytest.mark.parametrize('field,value', [('report_id', 'other'), ('candidate_sha256', 'a'*64),
    ('question_id', 'invented'), ('question_revision', 'a'*64), ('excerpts', ['not present']), ('excerpts', [''])])
def test_literal_excerpts_and_original_question_bindings_cannot_be_invented(tmp_path, field, value):
    path, row = source_db(tmp_path)
    value_bundle = bundle(row)
    value_bundle['decisions'][0]['evidence'][0][field] = value
    with pytest.raises(ValueError):
        repository(path).adopt(value_bundle, apply=True)


def test_legacy_null_question_identity_is_preserved_and_json_notes_are_supported(tmp_path):
    row = observation(payload={'question_id': None, 'question_revision': None,
        'notes': json.dumps({'body': 'Keep negative amounts'}, ensure_ascii=True)})
    path, row = source_db(tmp_path, row)
    repo = repository(path)
    value_bundle = bundle(row)
    saved = repo.adopt(value_bundle, apply=True)['entries'][0]
    assert saved['evidence'][0]['question_id'] is None and saved['evidence'][0]['question_revision'] is None
    value_bundle['decisions'][0]['evidence'][0]['question_id'] = 'new-id'
    with pytest.raises(ValueError):
        repo.adopt(value_bundle, apply=True)


@pytest.mark.parametrize('rule_change', [dict(report_ids=['report-b']), dict(scope=[]),
    dict(content={}), dict(content={'notes': 'not a definition'}), dict(aliases=['x']*21),
    dict(technical_binding={'status': 'approved', 'physical_refs': []}),
    dict(technical_binding={'status': 'pending', 'physical_refs': ['table:invented']}),
    dict(source_id='invented-source'), dict(valid_until='2025-01-01')])
def test_definition_contract_rejects_widening_or_invented_physical_context(tmp_path, rule_change):
    path, row = source_db(tmp_path)
    before = snapshot(path)
    with pytest.raises(ValueError):
        repository(path).adopt(bundle(row, **rule_change), apply=True)
    assert snapshot(path) == before


def test_batch_validates_every_decision_before_schema_and_appends(tmp_path):
    path, row = source_db(tmp_path)
    value_bundle = bundle(row)
    late = deepcopy(value_bundle['decisions'][0])
    late['rule']['entry_id'] = 'late-invalid'
    late['evidence'][0]['excerpts'] = ['absent']
    value_bundle['decisions'].append(late)
    before = snapshot(path)
    with pytest.raises(ValueError):
        repository(path).adopt(value_bundle, apply=True)
    assert snapshot(path) == before


def test_collision_rolls_back_batch_and_raw_source_text_change_is_detected(tmp_path):
    path, row = source_db(tmp_path)
    repo = repository(path)
    repo.adopt(bundle(row), apply=True)
    before = snapshot(path)
    value_bundle = bundle(row, entry_id='first-new')
    collision = deepcopy(bundle(row)['decisions'][0])
    collision['rule']['content']['definition'] = 'Changed interpretation'
    value_bundle['decisions'].append(collision)
    with pytest.raises(ValueError, match='immutable|collision'):
        repo.adopt(value_bundle, apply=True)
    assert snapshot(path) == before
    with sqlite3.connect(path) as db:
        db.execute('UPDATE knowledge_observations SET record=?', (json.dumps(row, ensure_ascii=False, indent=2),))
    before = snapshot(path)
    with pytest.raises(ValueError, match='immutable|collision|changed'):
        repo.adopt(bundle(row), apply=True)
    assert snapshot(path) == before


def test_revoke_is_append_only_bound_to_head_and_cannot_resurrect(tmp_path):
    path, row = source_db(tmp_path)
    repo = repository(path)
    saved = repo.adopt(bundle(row), apply=True)['entries'][0]
    kwargs = dict(reason='Owner withdrew definition', authorization=bundle(row)['authorization'])
    with pytest.raises(ValueError, match='fingerprint|head'):
        repo.revoke(saved['entry_id'], expected_sha256='f'*64, **kwargs)
    revoked = repo.revoke(saved['entry_id'], expected_sha256=saved['sha256'], **kwargs)
    assert revoked['version'] == 2 and revoked['status'] == 'revoked'
    assert revoked['definition_reuse_approved'] is False
    assert repo.history(saved['entry_id']) == [saved, revoked]
    assert repo.retrieve(context())['entries'] == []
    before = snapshot(path)
    with pytest.raises(ValueError, match='revoked|resurrect'):
        repo.adopt(bundle(row), apply=True)
    assert snapshot(path) == before


def test_conflicting_alias_and_kind_scope_are_returned_without_arbitrary_selection(tmp_path):
    path, row = source_db(tmp_path)
    repo = repository(path)
    value_bundle = bundle(row)
    second = deepcopy(value_bundle['decisions'][0])
    second['rule'].update(entry_id='other', term='Distinct Canonical', aliases=['ＡＭＯＵＮＴ'],
        content={'definition': 'Alternative interpretation'})
    independent = deepcopy(second)
    independent['rule'].update(entry_id='independent', kind='formula')
    value_bundle['decisions'].extend([second, independent])
    repo.adopt(value_bundle, apply=True)
    result = repo.retrieve(context())
    assert [e['entry_id'] for e in result['entries']] == ['independent']
    assert result['conflicts'][0]['entry_ids'] == ['amount-definition', 'other']
    assert [e['entry_id'] for e in result['receipt']['entries']] == ['independent']


def test_readonly_dryrun_history_and_retrieve_do_not_create_receipts(tmp_path):
    path, row = source_db(tmp_path)
    repo = repository(path)
    saved = repo.adopt(bundle(row), apply=True)['entries'][0]
    reader = repository(path, readonly=True)
    before = snapshot(path)
    assert reader.adopt(bundle(row))['added'] == 0
    assert reader.history(saved['entry_id']) == [saved]
    assert reader.retrieve(context(), record_use=False)['entries'] == [saved]
    with pytest.raises(PermissionError, match='readonly'):
        reader.adopt(bundle(row), apply=True)
    with pytest.raises(PermissionError, match='readonly'):
        reader.retrieve(context())
    with pytest.raises(PermissionError, match='readonly'):
        reader.revoke(saved['entry_id'], reason='withdrawn', authorization=bundle(row)['authorization'], expected_sha256=saved['sha256'])
    assert snapshot(path) == before


def test_concurrent_identical_writers_converge_without_duplicate_versions(tmp_path):
    path, row = source_db(tmp_path)
    def apply_once(_):
        return repository(path).adopt(bundle(row), apply=True)['added']
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(apply_once, range(2))) == [0, 1]
    assert len(repository(path).history('amount-definition')) == 1


def test_apply_reads_observations_under_one_immediate_transaction(tmp_path, monkeypatch):
    path, row = source_db(tmp_path)
    repo = repository(path)
    statements = []
    connect = repo._connect
    def traced_connect(**kwargs):
        db = connect(**kwargs)
        db.set_trace_callback(statements.append)
        return db
    monkeypatch.setattr(repo, '_connect', traced_connect)
    repo.adopt(bundle(row), apply=True)
    assert statements.count('BEGIN IMMEDIATE') == 1 and statements.count('COMMIT') == 1
    observation_read = next(i for i, sql in enumerate(statements) if sql.startswith('SELECT record FROM knowledge_observations'))
    assert statements.index('BEGIN IMMEDIATE') < observation_read


def test_bundle_over_64k_is_supported_within_explicit_batch_budget(tmp_path):
    path, row = source_db(tmp_path)
    value_bundle = bundle(row)
    value_bundle['decisions'][0]['rule']['content']['definition'] = 'A'*70000
    result = repository(path).adopt(value_bundle, apply=True)
    assert result['added'] == 1


@pytest.mark.parametrize('change', [dict(extra='invented'), dict(report_ids=[]),
    dict(terms=[]), dict(scope=[]), dict(on_date='invalid'), dict(terms=['amount']*21)])
def test_retrieval_requires_exact_bounded_explicit_context(tmp_path, change):
    path, _ = source_db(tmp_path)
    with pytest.raises(ValueError):
        repository(path).retrieve(context(**change), record_use=False)


@pytest.mark.parametrize('change', [dict(kind='automatic'), dict(reference=''),
    dict(request_sha256='invalid'), dict(curator=''), dict(role='finance')])
def test_owner_authorization_is_explicit_and_separate_from_original_reviewer(tmp_path, change):
    path, row = source_db(tmp_path)
    value_bundle = bundle(row)
    value_bundle['authorization'].update(change)
    with pytest.raises(ValueError):
        repository(path).adopt(value_bundle, apply=True)


def test_original_explicit_role_is_preserved_without_audience_default(tmp_path):
    path, row = source_db(tmp_path, observation(payload={'audience': None, 'role': 'it'}))
    saved = repository(path).adopt(bundle(row), apply=True)['entries'][0]
    assert saved['evidence'][0]['role'] == 'it'


def test_stored_definition_payload_and_record_are_both_fingerprint_checked(tmp_path):
    path, row = source_db(tmp_path)
    repo = repository(path)
    repo.adopt(bundle(row), apply=True)
    with sqlite3.connect(path) as db:
        db.execute('UPDATE knowledge_definitions SET payload=?', ('{}',))
    with pytest.raises(ValueError, match='fingerprint'):
        repo.retrieve(context())
    with pytest.raises(ValueError, match='fingerprint'):
        repo.history('amount-definition')


def legacy_observation(**changes):
    """The exact older per-answer protocol, with original modern identity absent."""
    row = observation()
    payload = dict(audience='finance', reviewer='Original reviewer', overall='待确认',
        note='Overall report comments do not define individual answers.', updated='2026-01-01',
        answers=[dict(id=1, title='Amount signs', state='已确认', note='Keep negative amounts'),
                 dict(id=2, title='Missing amounts', state='待确认', note='Missing amounts remain missing.')])
    payload.update(changes)
    archive = row['original_record']
    archive['original']['payload'] = json.dumps(payload, ensure_ascii=False)
    archive['original_sha256'] = hashlib.sha256(encoded(archive['original'])).hexdigest()
    row['source_sha256'] = hashlib.sha256(encoded(archive)).hexdigest()
    row['sha256'] = fingerprint({key: value for key, value in row.items() if key != 'sha256'})
    return row


def test_legacy_per_answer_notes_keep_original_question_witness_and_null_revision(tmp_path):
    path, row = source_db(tmp_path, legacy_observation())
    before = snapshot(path)
    repo = repository(path)
    prepared = repo.adopt(bundle(row))
    assert prepared['applied'] is False and prepared['added'] == 1
    assert snapshot(path) == before
    saved = repo.adopt(bundle(row), apply=True)['entries'][0]
    source = saved['evidence'][0]
    assert source['question_id'] is None and source['question_revision'] is None
    assert source['legacy_answer_witnesses'] == [dict(
        excerpt='Keep negative amounts', id=1, title='Amount signs', state='已确认')]
    assert json.loads(source['observation_record_text']) == row
    assert saved['business_approved'] is False and saved['physical_execution_approved'] is False
    after = snapshot(path)
    assert all(after[name] == value for name, value in before.items())
    assert repo.adopt(bundle(row), apply=True)['added'] == 0
    assert snapshot(path) == after


def test_pending_legacy_answer_can_witness_explicit_instruction_body_only(tmp_path):
    path, row = source_db(tmp_path, legacy_observation())
    value_bundle = bundle(row)
    value_bundle['decisions'][0]['evidence'][0]['excerpts'] = ['Missing amounts remain missing.']
    source = repository(path).adopt(value_bundle, apply=True)['entries'][0]['evidence'][0]
    assert source['legacy_answer_witnesses'] == [dict(
        excerpt='Missing amounts remain missing.', id=2, title='Missing amounts', state='待确认')]


@pytest.mark.parametrize('excerpts', [['Amount signs'], ['已确认'],
    ['Overall report comments'], ['Keep negative amountsMissing amounts remain missing.']])
def test_legacy_title_state_top_level_note_and_cross_answer_concatenation_are_not_evidence(tmp_path, excerpts):
    path, row = source_db(tmp_path, legacy_observation())
    value_bundle = bundle(row)
    value_bundle['decisions'][0]['evidence'][0]['excerpts'] = excerpts
    before = snapshot(path)
    with pytest.raises(ValueError, match='excerpt|Excerpt|notes|note'):
        repository(path).adopt(value_bundle, apply=True)
    assert snapshot(path) == before


@pytest.mark.parametrize('state', ['rejected', 'REJECTED ', ' ＲＥＪＥＣＴＥＤ ', '已拒绝', '拒绝'])
def test_explicitly_rejected_legacy_answer_cannot_confirm_a_definition(tmp_path, state):
    row = legacy_observation(answers=[dict(id=1, title='Amount signs', state=state, note='Keep negative amounts')])
    path, row = source_db(tmp_path, row)
    before = snapshot(path)
    with pytest.raises(ValueError, match='rejected|excerpt|Excerpt|note'):
        repository(path).adopt(bundle(row), apply=True)
    assert snapshot(path) == before


def test_rejected_duplicate_text_does_not_become_a_witness_for_eligible_answer(tmp_path):
    path, row = source_db(tmp_path, legacy_observation(answers=[
        dict(id=1, title='Rejected answer', state='rejected', note='Keep negative amounts'),
        dict(id=2, title='Separate explicit answer', state='待确认', note='Keep negative amounts')]))
    source = repository(path).adopt(bundle(row), apply=True)['entries'][0]['evidence'][0]
    assert source['legacy_answer_witnesses'] == [dict(
        excerpt='Keep negative amounts', id=2, title='Separate explicit answer', state='待确认')]


@pytest.mark.parametrize('changes', [dict(question_id='invented'), dict(question_revision='d'*64),
    dict(question_id='amount-policy', question_revision='d'*64), dict(notes='Other original notes'),
    dict(notes=None), dict(notes='')])
def test_legacy_answers_do_not_override_modern_identity_or_present_notes_field(tmp_path, changes):
    path, row = source_db(tmp_path, legacy_observation(**changes))
    with pytest.raises(ValueError):
        repository(path).adopt(bundle(row), apply=True)


@pytest.mark.parametrize('answers', [None, {}, [],
    [dict(id=1, title='Amount', state='已确认', note='Keep negative amounts')]*101,
    [dict(id=True, title='Amount', state='已确认', note='Keep negative amounts')],
    [dict(id='1', title='Amount', state='已确认', note='Keep negative amounts')],
    [dict(id=1, title=None, state='已确认', note='Keep negative amounts')],
    [dict(id=1, title='Amount', state=None, note='Keep negative amounts')],
    [dict(id=1, title='Amount', state='已确认', note=None)],
    [dict(id=1, title='Amount', state='已确认', note='X'*65537)],
    [dict(id=1, title='Amount', state='已确认')],
    [dict(id=1, title='Amount', state='已确认', note='Keep negative amounts', invented=True)],
    [dict(id=1, title='First', state='已确认', note='Keep negative amounts'),
     dict(id=1, title='Second', state='待确认', note='Other')]])
def test_legacy_answer_protocol_is_bounded_typed_and_unambiguous(tmp_path, answers):
    path, row = source_db(tmp_path, legacy_observation(answers=answers))
    before = snapshot(path)
    with pytest.raises(ValueError):
        repository(path).adopt(bundle(row), apply=True)
    assert snapshot(path) == before


def test_valid_legacy_early_decision_and_late_rejected_evidence_roll_back_whole_batch(tmp_path):
    path, row = source_db(tmp_path, legacy_observation())
    value_bundle = bundle(row)
    late = deepcopy(value_bundle['decisions'][0])
    late['rule']['entry_id'] = 'late-invalid'
    late['evidence'][0]['excerpts'] = ['Amount signs']
    value_bundle['decisions'].append(late)
    before = snapshot(path)
    with pytest.raises(ValueError):
        repository(path).adopt(value_bundle, apply=True)
    assert snapshot(path) == before


@pytest.mark.parametrize('answer_id', [0, -1, 1])
def test_legacy_typed_original_identity_is_preserved_without_invented_new_id_constraints(tmp_path, answer_id):
    path, row = source_db(tmp_path, legacy_observation(answers=[
        dict(id=answer_id, title='', state='', note='Keep negative amounts')]))
    source = repository(path).adopt(bundle(row), apply=True)['entries'][0]['evidence'][0]
    assert source['legacy_answer_witnesses'] == [dict(
        excerpt='Keep negative amounts', id=answer_id, title='', state='')]


def test_legacy_empty_unrelated_note_remains_raw_and_all_matching_eligible_witnesses_are_kept(tmp_path):
    path, row = source_db(tmp_path, legacy_observation(answers=[
        dict(id=1, title='First', state='待确认', note='Keep negative amounts'),
        dict(id=2, title='Second', state='已确认', note='Keep negative amounts'),
        dict(id=3, title='Unanswered', state='待确认', note='')]))
    source = repository(path).adopt(bundle(row), apply=True)['entries'][0]['evidence'][0]
    assert source['legacy_answer_witnesses'] == [
        dict(excerpt='Keep negative amounts', id=1, title='First', state='待确认'),
        dict(excerpt='Keep negative amounts', id=2, title='Second', state='已确认')]
    assert json.loads(source['observation_record_text']) == row


@pytest.mark.parametrize('changes', [dict(extra='not the known protocol'), dict(role='finance')])
def test_legacy_undefined_top_level_protocol_fields_cannot_unlock_fallback(tmp_path, changes):
    path, row = source_db(tmp_path, legacy_observation(**changes))
    with pytest.raises(ValueError, match='legacy answer payload'):
        repository(path).adopt(bundle(row), apply=True)


def test_legacy_explicit_null_modern_fields_remain_null(tmp_path):
    path, row = source_db(tmp_path, legacy_observation(question_id=None, question_revision=None))
    source = repository(path).adopt(bundle(row), apply=True)['entries'][0]['evidence'][0]
    assert source['question_id'] is None and source['question_revision'] is None
    assert source['legacy_answer_witnesses'][0]['id'] == 1
