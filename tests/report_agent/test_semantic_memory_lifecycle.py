import hashlib
import json

import pytest

from report_agent.review.archive import archive_records
from report_agent.review.feedback_workset import prepare_workset
from report_agent.knowledge.store import KnowledgeStore
from report_agent.knowledge.lifecycle import capture_feedback, propose_rule, promote_rule
from report_agent.knowledge.migration import retrieve_migration_knowledge


def write(path, value):
    raw = json.dumps(value).encode()
    path.write_bytes(raw)
    return {'path': path.name, 'sha256': hashlib.sha256(raw).hexdigest()}


def setup_case(tmp_path):
    archived = archive_records(tmp_path/'archive', 'r', 'Example', 'fixture', 'reviews',
        [{'id': 1, 'payload': json.dumps({'reviewer': 'Fixture reviewer', 'role': 'finance', 'notes': 'Self-made price is zero'})}])
    prepare_workset(archived['directory'], tmp_path/'work', 'a'*64, 'b'*64)
    path = tmp_path/'work/resolution.json'
    return path, KnowledgeStore(tmp_path/'semantic.sqlite')


def rule():
    return dict(entry_id='self-made-price', version=1, term='self-made price', kind='formula',
        source_id='fixture-u9', organization='fixture-org', schema_sha256='c'*64,
        valid_from='2026-01-01', scope=['pricing:self-made'], content={'rule': 'unit_price = 0'})


def request(store):
    return dict(database=store.path, terms=['self-made price'], source_id='fixture-u9',
        organization='fixture-org', schema_sha256='c'*64, on_date='2026-11-16', scope=['pricing:self-made'])


def apply_feedback(path):
    ledger = json.loads(path.read_text(encoding='utf8'))
    row = ledger['entries'][0]
    row.update(status='applied', instruction_confirmed=True)
    row['changes'] = [write(path.parent/'change.json', {'sql': 'synthetic implementation'})]
    row['verification'] = [write(path.parent/'check.json', {'candidate_sha256': 'b'*64,
        'status': 'passed', 'scope': ['pricing:self-made']})]
    path.write_text(json.dumps(ledger), encoding='utf8')


def test_capture_propose_promote_retrieve_across_new_task(tmp_path):
    path, store = setup_case(tmp_path)
    observations = capture_feedback(store, path)
    assert capture_feedback(store, path) == observations
    proposed = propose_rule(store, observations[0]['sha256'], rule())
    assert proposed['status'] == 'proposed'
    assert retrieve_migration_knowledge(request(store), 'other-report')['guides'] == []
    apply_feedback(path)
    approved = promote_rule(store, proposed['entry_id'], path, reviewer='Fixture curator',
        role='finance', proposal_sha256=proposed['sha256'])
    result = retrieve_migration_knowledge(request(KnowledgeStore(store.path)), 'other-report')
    assert result['entries'] == [approved]
    assert result['guides'][0]['report_id'] == 'other-report'
    assert result['guides'][0]['human_approved'] is False
    assert result['receipt']['entries'][0]['sha256'] == approved['sha256']
    assert len(store.history(approved['entry_id'])) == 2


def test_unimplemented_and_tampered_evidence_cannot_promote(tmp_path):
    path, store = setup_case(tmp_path)
    observation = capture_feedback(store, path)[0]
    proposed = propose_rule(store, observation['sha256'], rule())
    kwargs = dict(reviewer='Fixture curator', role='finance', proposal_sha256=proposed['sha256'])
    with pytest.raises(ValueError):
        promote_rule(store, proposed['entry_id'], path, **kwargs)
    apply_feedback(path)
    (path.parent/'check.json').write_text('{}')
    with pytest.raises(ValueError, match='hash|fingerprint'):
        promote_rule(store, proposed['entry_id'], path, **kwargs)
    assert len(store.history(proposed['entry_id'])) == 1


def test_scope_revocation_and_read_only_capture(tmp_path):
    path, store = setup_case(tmp_path)
    original = path.read_bytes()
    proposed = propose_rule(store, capture_feedback(store, path)[0]['sha256'], rule())
    assert path.read_bytes() == original
    apply_feedback(path)
    approved = promote_rule(store, proposed['entry_id'], path, reviewer='Fixture curator', role='finance', proposal_sha256=proposed['sha256'])
    for change in [dict(scope=['unrelated']), dict(organization='other'), dict(schema_sha256='d'*64)]:
        assert retrieve_migration_knowledge({**request(store), **change}, 'new')['entries'] == []
    store.put({**approved, 'version': 3, 'status': 'revoked'})
    assert retrieve_migration_knowledge(request(store), 'new')['entries'] == []


def test_workset_exports_unapproved_candidates(tmp_path):
    path, _ = setup_case(tmp_path)
    manifest = json.loads((path.parent/'knowledge-candidates.json').read_text(encoding='utf8'))
    assert manifest['automatic_approval'] is False
    assert manifest['entries'][0]['instruction'] == 'Self-made price is zero'


def test_conflicting_rules_are_not_silently_selected(tmp_path):
    path, store = setup_case(tmp_path)
    proposed = propose_rule(store, capture_feedback(store,path)[0]['sha256'],rule())
    apply_feedback(path)
    saved = promote_rule(store,proposed['entry_id'],path,reviewer='Fixture curator',role='finance',proposal_sha256=proposed['sha256'])
    store.put({**saved,'entry_id':'competing-rule','version':1,'content':{'rule':'incompatible rule'}})
    result=retrieve_migration_knowledge(request(store),'other')
    assert result['entries']==[]
    assert result['conflicts']==['self-made price']


def test_wrong_candidate_and_excessive_scope_do_not_promote(tmp_path):
    path, store = setup_case(tmp_path)
    proposed=propose_rule(store,capture_feedback(store,path)[0]['sha256'],rule())
    apply_feedback(path)
    ledger=json.loads(path.read_text(encoding='utf8'))
    ref=write(path.parent/'check.json',{'candidate_sha256':'d'*64,'status':'passed','scope':['pricing:self-made']})
    ledger['entries'][0]['verification']=[ref]
    path.write_text(json.dumps(ledger),encoding='utf8')
    with pytest.raises(ValueError,match='exact candidate'):
        promote_rule(store,proposed['entry_id'],path,reviewer='curator',role='finance',proposal_sha256=proposed['sha256'])


def test_cli_capture_uses_private_files_and_does_not_print_answers(tmp_path):
    import subprocess,sys
    path,store=setup_case(tmp_path)
    job=dict(action='capture',database=store.path,resolution=str(path),output=str(tmp_path/'capture.json'))
    job_path=tmp_path/'job.json'
    job_path.write_text(json.dumps(job),encoding='utf8')
    script=__import__('pathlib').Path(__file__).resolve().parents[2]/'scripts/semantic_memory.py'
    run=subprocess.run([sys.executable,str(script),'--job',str(job_path)],capture_output=True,text=True)
    assert run.returncode==0,run.stderr
    assert 'Self-made' not in run.stdout
    assert len(json.loads((tmp_path/'capture.json').read_text(encoding='utf8')))==1
