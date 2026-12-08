"""Scalar-only branches cannot change a fixed conditional output interface."""
import importlib.util
from pathlib import Path

import pytest

_spec=importlib.util.spec_from_file_location('conditional_schema_test_fixture',
    Path(__file__).with_name('test_conditional_native_schema.py'))
_fixture=importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_fixture)
job, SOURCE, derive_schema_evidence=_fixture.job, _fixture.SOURCE, _fixture.derive_schema_evidence


@pytest.mark.parametrize('branch',[
    'IF @n>0 SET @n=@n-1;',
    'IF @n>0 SELECT @n=COUNT(*) FROM dbo.source;',
    'IF @n>0 BEGIN SET @n=1; SELECT @n=MAX(qty) FROM dbo.source; END ELSE BEGIN SET @n=0; END;',
    'IF @n>0 BEGIN RETURN; END ELSE BEGIN SET @n=0; END;',
])
@pytest.mark.parametrize('position',['before_create','after_create'])
def test_scalar_only_if_else_preserves_conditional_schema(tmp_path,branch,position):
    anchor='CREATE TABLE' if position=='before_create' else 'IF @n=0 RETURN;'
    source=SOURCE.replace(anchor,branch+' '+anchor)
    proof=derive_schema_evidence(job(tmp_path,source))
    assert [c['name'] for c in proof['columns']]==['code','qty']
    assert all(proof[k] is False for k in ('values_available','execution_verified','comparison_authorized'))


@pytest.mark.parametrize('branch',[
    'IF @n>0 SELECT qty FROM dbo.source;',
    'IF @n>0 SELECT @n=qty,code FROM dbo.source;',
    'IF @n>0 EXEC(@sql);',
    'IF @n>0 DROP TABLE tempdb..result;',
    'IF @n>0 CREATE TABLE tempdb..result(code varchar(500),qty int);',
    'IF @n>0 BEGIN SET @n=1; SELECT qty FROM dbo.source; END;',
    'IF @n>0 SET @n=1 ELSE SELECT qty FROM dbo.source;',
])
def test_conditional_schema_or_output_changes_rejected(tmp_path,branch):
    source=SOURCE.replace('IF @n=0 RETURN;',branch)
    with pytest.raises(ValueError):derive_schema_evidence(job(tmp_path,source))


def test_scalar_changes_to_dynamic_variable_do_not_prove_guard_success(tmp_path):
    # Captures remain structurally checked; equality is an actual execution gate.
    source=SOURCE.replace('IF @n=0 RETURN;',"IF @n>0 SET @sql=N'different dynamic text';")
    proof=derive_schema_evidence(job(tmp_path,source))
    assert proof['execution_verified'] is False
    assert proof['values_available'] is False
    assert proof['comparison_authorized'] is False
