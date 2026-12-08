import pytest

from report_agent.portal.registered_report_preview import preview_registered_report


def bindings():
    requirement = {'fields': [{'id': 'date', 'label': 'First issue'},
                              {'id': 'age', 'label': 'Age'}],
                   'scope': {'organization': {'state': 'confirmed', 'value': 'DEMO02'}}}
    runtime = {'database': 'D', 'source_id': 'test', 'resources': [
        {'database': 'D', 'schema': 'dbo', 'table': 'Ledger',
         'source_sha256': 'a'*64, 'provenance': 'test fixture',
         'columns': [{'name': 'ID', 'type': 'int'}, {'name': 'Org', 'type': 'nvarchar'},
                     {'name': 'IssueDate', 'type': 'date'}]}]}
    ref = 'schema:u9:column:dbo.Ledger.IssueDate'
    recipe = {'organization': 'DEMO02', 'org_column': 'i.Org',
              'columns': {'First issue': {'type': 'date', 'ref_id': ref},
                          'Age': {'type': 'integer', 'ref_id': ref, 'operation': 'elapsed_days'}},
              'sql': """SELECT TOP (21) i.ID AS row_identity,
              i.IssueDate AS [First issue], i.IssueDate AS [Age]
              FROM D.dbo.Ledger i WHERE i.Org=@org AND i.IssueDate<=CAST(@as_of AS date)
              ORDER BY i.ID"""}
    return recipe, requirement, runtime, {'date':ref, 'age':ref}


def test_measures_only_confirmed_columns_with_required_organization(tmp_path):
    recipe, requirement, runtime, accepted = bindings()
    accepted.pop('date')
    calls = []

    def fetch(sql, limit):
        calls.append(sql)
        assert limit == 21
        assert 'DEMO02' in sql and '2026-12-07' in sql
        return [{'row_identity': 1, 'age': '2026-10-23'}, {'row_identity': 2, 'age': None}]

    result = preview_registered_report(recipe,requirement,accepted,runtime,tmp_path,
                                       fetch=fetch,as_of='2026-12-07')
    assert result['snapshot']['rows'] == [[None, 45], [None, None]]
    assert result['snapshot']['unretrieved_columns'] == ['date']
    assert len(calls) == 1
    assert preview_registered_report(recipe,requirement,accepted,runtime,tmp_path,
                                     fetch=fetch,as_of='2026-12-07') == result
    assert len(calls) == 1


@pytest.mark.parametrize('use_variant', [True, False])
def test_saved_source_controls_expression_even_when_label_is_same(tmp_path, use_variant):
    recipe, requirement, runtime, accepted = bindings()
    res = runtime['resources'][0]
    res['columns'].append({'name': 'DisplayName', 'type': 'nvarchar'})
    alternate = 'schema:u9:column:dbo.Ledger.DisplayName'
    recipe['columns']['First issue']['variants'] = [
        {'ref_id': alternate, 'type': 'text', 'projection': 'date_display'}]
    recipe['sql'] = recipe['sql'].replace('i.IssueDate AS [First issue],',
                                         'i.IssueDate AS [First issue], i.DisplayName AS date_display,')
    if use_variant:
        accepted['date'] = alternate

    def fetch(sql, limit):
        assert ('i.DisplayName AS [date]' in sql) == use_variant
        assert ('i.IssueDate AS [date]' in sql) != use_variant
        return [{'row_identity': 1, 'date': 'localized name' if use_variant else '2026-10-23',
                 'age': '2026-10-23'}]

    result = preview_registered_report(recipe, requirement, accepted, runtime, tmp_path,
                                       fetch=fetch, as_of='2026-12-07')
    assert result['snapshot']['rows'] == [['localized name' if use_variant else '2026-10-23', 45]]
    assert result['snapshot']['columns'][0]['type'] == ('text' if use_variant else 'date')


@pytest.mark.parametrize('fault', ['duplicated_rows','missing_scope','or_scope'])
def test_registered_preview_rejects_row_duplication_or_weakened_scope(tmp_path,fault):
    recipe, requirement, runtime, accepted = bindings()
    if fault == 'missing_scope':
        recipe['sql'] = recipe['sql'].replace('WHERE i.Org=@org AND','WHERE')
    if fault == 'or_scope':
        recipe['sql'] = recipe['sql'].replace('WHERE i.Org=@org','WHERE (i.Org=@org OR i.ID=1)')

    def fetch(*_):
        if fault != 'duplicated_rows':
            pytest.fail('unscoped SELECT was issued')
        return [{'row_identity':1,'date':'2026-10-20','age':48}]*2

    with pytest.raises(ValueError):
        preview_registered_report(recipe,requirement,accepted,runtime,tmp_path,fetch=fetch,
                                  as_of='2026-12-07')


def test_reporting_choice_queries_new_projection_without_changing_saved_field(tmp_path):
    recipe,requirement,runtime,accepted=bindings()
    recipe['sql']=recipe['sql'].replace('i.IssueDate AS [Age]','i.IssueDate AS [Age], i.ID AS decided')
    calls=[]

    def fetch(sql,limit):
        projected='AS [age]' in sql
        calls.append(projected)
        row={'row_identity':1,'date':'2026-10-23'}
        return [{**row,'age':123}] if projected else [row]

    def preview(choice):
        return preview_registered_report(recipe,requirement,accepted,runtime,tmp_path,fetch=fetch,
                                         as_of='2026-12-07',decisions=choice,managed_fields={'age'})

    before=preview({})
    assert before['snapshot']['rows']==[['2026-10-23',None]]
    assert before['snapshot']['unretrieved_columns']==['age']
    chosen=preview({'age':{'label':'已核验口径','effect':'本次样本','action':{
        'kind':'projection','projection':'decided','type':'integer'}}})
    assert chosen['snapshot']['rows']==[['2026-10-23',123]]
    assert chosen['snapshot']['unretrieved_columns']==[]
    assert calls==[False,True]
    assert accepted['age']=='schema:u9:column:dbo.Ledger.IssueDate'
