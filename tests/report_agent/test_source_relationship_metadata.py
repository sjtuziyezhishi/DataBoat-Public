"""Synthetic catalog packets; no enterprise rows, procedures or connections."""
import pytest

from report_agent.connectors.source_relationship_metadata import discover_procedure_names, probe_foreign_keys


FK_COLUMNS=['fk_name','parent_schema','parent_table','parent_column','referenced_schema',
    'referenced_table','referenced_column','column_ordinal','is_disabled','is_not_trusted']


class Transport:
    def __init__(self,columns,rows,database='warehouse'):
        self.columns=columns;self.rows=rows;self.database=database;self.calls=[];self.preflights=0
    def preflight(self):
        self.preflights+=1
        return {'connected':True,'database':self.database}
    def _preview(self,sql,limit):
        self.calls.append((sql,limit))
        return {'data':{'columns':[{'columnName':name} for name in self.columns],'rows':self.rows}}


def test_procedure_discovery_returns_only_names_never_definitions_or_execution():
    t=Transport(['name','object_type'],[['refresh_totals','P']])
    result=discover_procedure_names(t,database='warehouse',schema='dbo',contains_identifier='totals',max_matches=2)
    assert result['modules']==[{'name':'refresh_totals','object_type':'P'}]
    assert result['selected_scope_complete'] is True
    sql,limit=t.calls[0]
    assert sql.startswith('SELECT TOP (2) ') and "o.type='P'" in sql
    assert 'CHARINDEX' in sql and 'sys.sql_modules' in sql
    assert 'EXEC' not in sql and 'm.definition AS' not in sql
    assert result['definition_executed'] is False and result['database_modified'] is False


def test_procedure_discovery_at_limit_does_not_claim_completeness():
    t=Transport(['name','object_type'],[['one','P']])
    result=discover_procedure_names(t,database='warehouse',schema='dbo',contains_identifier='totals',max_matches=1)
    assert result['selected_scope_complete'] is False


@pytest.mark.parametrize('change',[{'contains_identifier':"a'; EXEC x--"},{'max_matches':True},
    {'max_matches':21},{'database':'other'},{'approved_databases':['other']}])
def test_procedure_discovery_rejects_unbounded_or_unapproved_targets(change):
    t=Transport(['name','object_type'],[])
    args=dict(database='warehouse',schema='dbo',contains_identifier='totals');args.update(change)
    with pytest.raises(ValueError):discover_procedure_names(t,**args)
    assert not t.calls


def test_procedure_discovery_rejects_wrong_packet_type():
    t=Transport(['name','object_type'],[['some_view','V']])
    with pytest.raises(ValueError):discover_procedure_names(t,database='warehouse',schema='dbo',contains_identifier='totals')


def fk_packet(rows=None):
    return Transport(FK_COLUMNS,rows if rows is not None else [
        ['fk_lines_header','dbo','Lines','HeaderId','dbo','Headers','ID','1','0','1']])


def test_fk_metadata_records_catalog_flags_not_live_cardinality_or_business_approval():
    t=fk_packet()
    result=probe_foreign_keys(t,database='warehouse',schema='dbo',tables=['Lines'],max_rows=10)
    assert result['complete'] is True and result['rows'][0]['is_not_trusted']==1
    assert result['rows'][0]['column_ordinal']==1
    assert result['outside_selected_objects']==[{'schema':'dbo','table':'Headers'}]
    sql,limit=t.calls[0]
    assert limit==11 and sql.startswith('SELECT TOP (11) ')
    for name in ['foreign_keys','foreign_key_columns','schemas','tables','columns']:
        assert 'sys.'+name in sql
    assert result['business_rows_read'] is False
    assert result['live_cardinality_verified'] is False and result['business_mapping_verified'] is False


def test_empty_fk_catalog_does_not_prove_application_joins_absent():
    result=probe_foreign_keys(fk_packet([]),database='warehouse',schema='dbo',tables=['Lines'])
    assert result['rows']==[] and result['complete'] is True
    assert result['application_relationships_complete'] is False


def test_fk_over_budget_is_rejected_not_silently_truncated():
    t=fk_packet([
        ['fk_lines_header','dbo','Lines','HeaderId','dbo','Headers','ID','1','0','0'],
        ['fk_lines_header','dbo','Lines','Tenant','dbo','Headers','Tenant','2','0','0']])
    with pytest.raises(ValueError,match='budget'):
        probe_foreign_keys(t,database='warehouse',schema='dbo',tables=['Lines'],max_rows=1)


@pytest.mark.parametrize('change',[{'tables':[]},{'tables':['Lines']*21},{'tables':['Lines','lines']},
    {'tables':["Lines]; DELETE x--"]},{'max_rows':True},{'max_rows':5001},{'database':'other'},
    {'approved_databases':['other']}])
def test_fk_invalid_scope_rejected_before_read(change):
    t=fk_packet();args=dict(database='warehouse',schema='dbo',tables=['Lines']);args.update(change)
    with pytest.raises(ValueError):probe_foreign_keys(t,**args)
    assert not t.calls


@pytest.mark.parametrize('row',[
    ['fk_other','dbo','Other','ID','dbo','Unrelated','ID','1','0','0'],
    ['fk_lines_header','dbo','Lines','HeaderId','dbo','Headers','ID','0','0','0'],
    ['fk_lines_header','dbo','Lines','HeaderId','dbo','Headers','ID','1','2','0']])
def test_fk_wrong_or_malformed_identity_rejected(row):
    with pytest.raises(ValueError):probe_foreign_keys(fk_packet([row]),database='warehouse',schema='dbo',tables=['Lines'])


def test_explicit_cross_database_metadata_preserves_real_default_identity():
    t=fk_packet();t.database='gateway'
    result=probe_foreign_keys(t,database='warehouse',schema='dbo',tables=['Lines'],approved_databases=['warehouse'])
    assert result['identity']['database']=='gateway' and result['database']=='warehouse'
    assert '[warehouse].sys.foreign_keys' in t.calls[0][0]


def test_readonly_fk_response_preserves_unicode_names_without_using_them_in_sql():
    row=['收货单关联','dbo','Lines','头记录','dbo','Headers','单据ID','1','0','0']
    t=fk_packet([row])
    result=probe_foreign_keys(t,database='warehouse',schema='dbo',tables=['Lines'])
    assert result['rows'][0]['fk_name']=='收货单关联'
    assert '收货单关联' not in t.calls[0][0] and '头记录' not in t.calls[0][0]


def test_readonly_procedure_name_response_supports_unicode_without_execution():
    t=Transport(['name','object_type'],[['生成产值数据','P']])
    result=discover_procedure_names(t,database='warehouse',schema='dbo',contains_identifier='totals')
    assert result['modules'][0]['name']=='生成产值数据'
    assert '生成产值数据' not in t.calls[0][0]


def test_both_statements_are_single_selects_over_only_fixed_sys_catalogs():
    import sqlglot
    from sqlglot import exp
    t=fk_packet();probe_foreign_keys(t,database='warehouse',schema='dbo',tables=['Lines'])
    p=Transport(['name','object_type'],[])
    discover_procedure_names(p,database='warehouse',schema='dbo',contains_identifier='totals')
    for sql,_ in t.calls+p.calls:
        statements=sqlglot.parse(sql,read='tsql')
        assert len(statements)==1 and isinstance(statements[0],exp.Select)
        assert all(table.catalog=='warehouse' and table.db=='sys' and table.name in
            {'foreign_keys','foreign_key_columns','schemas','tables','columns','objects','sql_modules'}
            for table in statements[0].find_all(exp.Table))


def test_native_sql_bit_flags_are_normalized_without_accepting_boolean_ordinals():
    row=['fk_lines_header','dbo','Lines','HeaderId','dbo','Headers','ID',1,False,True]
    result=probe_foreign_keys(fk_packet([row]),database='warehouse',schema='dbo',tables=['Lines'])
    assert result['rows'][0]['is_disabled']==0 and type(result['rows'][0]['is_disabled']) is int
    assert result['rows'][0]['is_not_trusted']==1 and type(result['rows'][0]['is_not_trusted']) is int
    row[7]=True
    with pytest.raises(ValueError):probe_foreign_keys(fk_packet([row]),database='warehouse',schema='dbo',tables=['Lines'])
