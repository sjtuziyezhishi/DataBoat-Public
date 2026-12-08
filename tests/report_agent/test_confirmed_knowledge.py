from copy import deepcopy
import pytest
from report_agent.knowledge.store import KnowledgeStore


def entry(**changes):
    value = dict(entry_id='term-name', version=1, term='name', kind='mapping', role='it',
        reviewer='human', status='approved', source_id='source', organization='org', schema_sha256='a'*64,
        valid_from='2026-01-01', valid_until='2026-12-31', raw_feedback_refs=['answer:1'],
        content={'column':'Name'}, scope=['field:name'])
    value.update(changes)
    return value


def retrieve(store, **changes):
    args = dict(term='name',source_id='source',organization='org',schema_sha256='a'*64,on_date='2026-06-01')
    args.update(changes)
    return store.retrieve(**args)


def test_idempotency_history_revocation_reopen(tmp_path):
    path = tmp_path/'knowledge.sqlite'
    store = KnowledgeStore(path)
    saved = store.put(entry())
    assert store.put(entry()) == saved
    with pytest.raises(ValueError):
        store.put(entry(content={'column':'Other'}))
    assert retrieve(KnowledgeStore(path)) == [saved]
    store.put(entry(version=2,status='revoked',raw_feedback_refs=['answer:2']))
    assert retrieve(store) == []
    assert len(store.history('term-name')) == 2


@pytest.mark.parametrize('changes', [dict(source_id='else'),dict(organization='else'),dict(schema_sha256='b'*64),dict(on_date='2027-01-01')])
def test_exact_scope(tmp_path, changes):
    store = KnowledgeStore(tmp_path/'db')
    store.put(entry())
    assert retrieve(store, **changes) == []


@pytest.mark.parametrize('status', ['proposed','conflicted','rejected','superseded'])
def test_unapproved_not_reused(tmp_path,status):
    store=KnowledgeStore(tmp_path/'db')
    store.put(entry(status=status))
    assert retrieve(store)==[]


def test_requires_human_feedback(tmp_path):
    store=KnowledgeStore(tmp_path/'db')
    for changes in [dict(role='ai'),dict(raw_feedback_refs=[]),dict(reviewer='')]:
        with pytest.raises(ValueError):
            store.put(entry(**changes))

def test_superseding_and_role_filter_and_receipt(tmp_path):
    from report_agent.knowledge.retrieve import retrieve_confirmed
    store=KnowledgeStore(tmp_path/'db')
    saved=store.put(entry())
    assert retrieve_confirmed(store,role='finance',term='name',source_id='source',organization='org',schema_sha256='a'*64,on_date='2026-06-01')==[]
    receipt=store.record_use([saved],'query.field:name',['field:name'],'b'*64)
    assert receipt['entries'][0]['sha256']==saved['sha256']
    store.put(entry(entry_id='replacement',supersedes='term-name'))
    assert [e['entry_id'] for e in retrieve(store)]==['replacement']


def test_revoked_version_cannot_receive_new_use_receipt(tmp_path):
    store=KnowledgeStore(tmp_path/'db')
    saved=store.put(entry())
    store.put(entry(version=2,status='revoked'))
    with pytest.raises(ValueError):
        store.record_use([saved],'query.field:name',['field:name'],'b'*64)
