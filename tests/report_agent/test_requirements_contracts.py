import copy
import pytest
from report_agent.requirements.contracts import load_requirement, artifact_hash


def valid_requirement():
    return dict(schema_version=1, report_id='orders', revision_id='r1', parent_revision_id=None,
                grain='order line', fields=[dict(id='amount', label='Amount', meaning='order amount')],
                scope={'organization': {'state': 'unknown', 'value': None}}, parameters=[], metrics=[])


def test_copy_unknown_and_hash():
    raw = valid_requirement()
    value = load_requirement(raw)
    assert value == raw and value is not raw
    assert artifact_hash(value) == artifact_hash(dict(reversed(list(value.items()))))
    assert artifact_hash(value) == artifact_hash({**value, 'sha256': 'ignored', 'created_at': 'now'})
    value['scope']['organization']['value'] = 'A'
    assert raw['scope']['organization']['value'] is None
    assert artifact_hash(value) != artifact_hash(raw)


@pytest.mark.parametrize('change', [
    lambda r: r['fields'].append(copy.deepcopy(r['fields'][0])),
    lambda r: r.update(grain=''),
    lambda r: r.update(parameters=[{'name':'x','type':'mystery'}]),
    lambda r: r.update(password='secret'),
    lambda r: r['fields'][0].update(password='secret'),
    lambda r: r['scope']['organization'].update(state='unknown', value='A'),
    lambda r: r.update(parameters=[{'name':'x','type':'integer','default':True}]),
])
def test_invalid_contract(change):
    value = valid_requirement()
    change(value)
    with pytest.raises(ValueError): load_requirement(value)

def test_contract_changes_invalidate_fingerprint():
    original=valid_requirement()
    for key,value in [('parameters',[{'name':'start','type':'date','default':'2026-01-01'}]),
                      ('metrics',[{'id':'total','formula':'SUM(amount)'}])]:
        changed={**original,key:value}
        assert artifact_hash(changed)!=artifact_hash(original)
        load_requirement(changed)
    with pytest.raises(ValueError): load_requirement({**original,'sha256':'stale'})


@pytest.mark.parametrize('change',[
    lambda r:r.update(metrics=[{'id':'total','formula':'sum(amount)','label':{'password':'secret'}}]),
    lambda r:r['scope']['organization'].update(state='confirmed',value=[{'password':'secret'}]),
    lambda r:r.update(parameters=[{'name':'date','type':'date','default':'bad-date'}]),
])
def test_nested_metadata_and_invalid_date_rejected(change):
    value=valid_requirement();change(value)
    with pytest.raises(ValueError):load_requirement(value)

def test_scope_cannot_carry_credential_keys():
    value=valid_requirement()
    value['scope']['password']={'state':'confirmed','value':'secret'}
    with pytest.raises(ValueError):load_requirement(value)
