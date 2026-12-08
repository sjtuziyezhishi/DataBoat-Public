import pytest

from report_agent.connectors.module_metadata import discover_module_names


class Metadata:
    def __init__(self, rows=None):
        self.calls=[];self.rows=rows if rows is not None else [['state_view','V']]
    def preflight(self):return {'connected':True,'database':'warehouse'}
    def _preview(self,sql,limit):
        self.calls.append((sql,limit))
        return {'data':{'columns':[{'columnName':'name'},{'columnName':'object_type'}], 'rows':self.rows}}


def test_discovery_is_only_fixed_finite_metadata_and_never_executes_a_definition():
    t=Metadata()
    r=discover_module_names(t,database='warehouse',schema='dbo',contains_identifier='approval_state')
    assert r['modules']==[{'name':'state_view','object_type':'V'}]
    assert r['selected_scope_complete']
    assert not r['definition_executed'] and not r['database_modified']
    assert 'sys.sql_modules' in t.calls[0][0]
    assert 'CHARINDEX' in t.calls[0][0] and t.calls[0][1]==20


@pytest.mark.parametrize('changes',[{'contains_identifier':"x';EXEC p--"},{'database':'other'},
    {'max_matches':21},{'max_matches':True},{'approved_databases':['wrong']}])
def test_discovery_rejects_unapproved_or_unbounded_input(changes):
    t=Metadata();kw={'database':'warehouse','schema':'dbo','contains_identifier':'approval_state'};kw.update(changes)
    with pytest.raises(ValueError):discover_module_names(t,**kw)
    assert not t.calls


def test_discovery_rejects_unexpected_object_types_and_marks_full_budget_incomplete():
    with pytest.raises(ValueError):discover_module_names(Metadata([['p','P']]),database='warehouse',schema='dbo',contains_identifier='approval_state')
    r=discover_module_names(Metadata([['v','V']]),database='warehouse',schema='dbo',contains_identifier='approval_state',max_matches=1)
    assert not r['selected_scope_complete']
