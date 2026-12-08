"""Compiled exact-text paths retain ordinary physical/read-only authorization."""
import pytest
from report_agent.evidence.paths import compile_path
from report_agent.execution.shared_validation import validate_evidenced_read_only_sql
from report_agent.execution.safety import UnsafeQueryError


def compiled_path():
 catalog={'dbo.root':['id','fk'],'dbo.target':['id','code','label']}
 return compile_path({'path_id':'exact','purpose':'measure exact text key coverage','joins':[{'table':'dbo.target','on':[{'left_alias':'r','left_column':'fk','right_column':'code','comparison':'text_exact'}]}],'value_alias':'j1','value_column':'label','target_key':'id'},catalog,{'root_table':'dbo.root','entity_keys':['id'],'filters':[]})


def test_compiler_exact_text_probe_passes_unchanged_physical_readonly_boundary():
 plan=compiled_path()
 validate_evidenced_read_only_sql(plan['probe_sql'],1,'tsql',plan['schema_refs'])
 assert 'COLLATE Latin1_General_100_BIN2' in plan['probe_sql'] and 'DATALENGTH' in plan['probe_sql']


@pytest.mark.parametrize('change',['unknown_column','cross_database','stacked_write'])
def test_text_exact_probe_does_not_gain_extra_physical_or_write_authority(change):
 plan=compiled_path();sql=plan['probe_sql']
 if change=='unknown_column':sql=sql.replace('j1.[label]','j1.[not_captured]')
 elif change=='cross_database':sql=sql.replace('[dbo].[target]','[master].[dbo].[target]')
 else:sql+='; DELETE FROM dbo.target'
 with pytest.raises(UnsafeQueryError):validate_evidenced_read_only_sql(sql,1,'tsql',plan['schema_refs'])
