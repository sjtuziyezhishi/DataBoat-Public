import pytest
from report_agent.ingestion.effective_parameters import resolve_effective_parameters


def cpt(a='dataset-a', b='dataset-b', shared=''):
    return (f'<WorkBook>{shared}<TableDataMap>'
            f'<TableData name="a"><Parameters><Parameter><Attributes name="p"/>'
            f'<O>{a}</O></Parameter></Parameters><Query>select ${{p}}</Query></TableData>'
            f'<TableData name="b"><Parameters><Parameter><Attributes name="p"/>'
            f'<O>{b}</O></Parameter></Parameters><Query>select ${{p}}</Query></TableData>'
            '</TableDataMap></WorkBook>').encode()


def test_selected_dataset_only():
    assert resolve_effective_parameters(cpt(), 'a')['parameters'] == {'p': 'dataset-a'}
    assert resolve_effective_parameters(cpt(), 'b')['parameters'] == {'p': 'dataset-b'}


def test_runtime_then_shared_then_selected_dataset():
    shared='<Parameters><Parameter name="p"><O>shared</O></Parameter></Parameters>'
    assert resolve_effective_parameters(cpt(shared=shared), 'a')['parameters'] == {'p': 'shared'}
    r=resolve_effective_parameters(cpt(shared=shared), 'a', runtime_parameters={'p':'runtime'})
    assert r['parameters'] == {'p':'runtime'}
    assert r['parameter_sources'] == {'p':'explicit_runtime'}


def test_unknown_serialization_or_formula_is_not_guessed():
    r=resolve_effective_parameters(cpt(a='\nframed'), 'a')
    assert r['state']=='requires_runtime_parameters'
    assert r['unresolved']==['p']
    raw=cpt().replace(b'<O>dataset-a</O>',b'<O t="F">GETDATE()</O>')
    assert resolve_effective_parameters(raw,'a')['parameters']=={}
    assert resolve_effective_parameters(raw,'a',runtime_parameters={'p':'original-fixture'})['parameters']=={'p':'original-fixture'}


def test_duplicate_dataset_or_parameter_refused():
    with pytest.raises(ValueError):resolve_effective_parameters(cpt().replace(b'name="b"',b'name="a"'),'a')
    with pytest.raises(ValueError):resolve_effective_parameters(cpt().replace(b'</Parameters>',b'<Parameter name="p"><O>x</O></Parameter></Parameters>',1),'a')


def test_macro_missing_default_requires_runtime():
    raw=b'<WorkBook><TableDataMap><TableData name="a"><Query>select ${missing}</Query></TableData></TableDataMap></WorkBook>'
    assert resolve_effective_parameters(raw,'a')['unresolved']==['missing']
    r=resolve_effective_parameters(raw,'a',runtime_parameters={'missing':None})
    assert r['parameters']=={'missing':None}
    assert r['expressions_executed'] is False
