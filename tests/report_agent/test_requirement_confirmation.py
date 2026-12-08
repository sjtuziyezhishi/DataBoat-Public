from copy import deepcopy
import pytest
from report_agent.requirements.confirmation import ConfirmationStore


def answer(store, **changes):
    values = dict(report_id='r', revision_id='v1', requirement_sha256='a'*64,
        candidate_sha256='b'*64, question_id='q', question_revision=1, role='finance',
        reviewer='human', decision='accepted', notes='Original answer', scope=['field:name'], idempotency_key='one')
    values.update(changes)
    return store.append_answer(**values)


def snap(store, **changes):
    values = dict(report_id='r', revision_id='v1', requirement_sha256='a'*64,
        candidate_sha256='b'*64, question_versions={'q':1})
    values.update(changes)
    return store.snapshot(**values)


def test_append_reopen_history_and_role_isolation(tmp_path):
    path = tmp_path/'answers.sqlite'
    store = ConfirmationStore(path)
    first = answer(store)
    assert answer(store) == first
    with pytest.raises(ValueError):
        answer(store, notes='changed')
    result = snap(ConfirmationStore(path))
    assert result['approved_scopes'] == {'finance':['field:name'], 'it':[]}
    assert result['answers'][0]['notes'] == 'Original answer'
    assert len(result['sha256']) == 64
    answer(store, decision='rejected', idempotency_key='two')
    result = snap(store)
    assert len(result['answers']) == 2
    assert result['approved_scopes']['finance'] == []
    assert result['current_answers'][0]['decision'] == 'rejected'


@pytest.mark.parametrize('change', [dict(report_id='other'),dict(revision_id='v2'),
    dict(requirement_sha256='c'*64),dict(candidate_sha256='d'*64),dict(question_versions={'q':2})])
def test_no_approval_inheritance(tmp_path, change):
    store = ConfirmationStore(tmp_path/'db')
    answer(store)
    result = snap(store, **change)
    assert not any(result['approved_scopes'].values())


@pytest.mark.parametrize('change', [dict(role='ai'), dict(decision='approved'),dict(scope='all'),dict(scope=[]), dict(candidate_sha256='bad')])
def test_invalid_answer_rejected(tmp_path, change):
    with pytest.raises(ValueError):
        answer(ConfirmationStore(tmp_path/'db'), **change)

def test_disagreement_never_silently_approves_scope(tmp_path):
    store=ConfirmationStore(tmp_path/'db')
    answer(store)
    answer(store,reviewer='second-human',decision='rejected',idempotency_key='two')
    assert snap(store)['approved_scopes']['finance']==[]
