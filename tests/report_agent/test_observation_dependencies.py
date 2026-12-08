import pytest
from report_agent.evidence.schema_scope import observation_dependency_closure, table_owner


def test_measured_cross_table_fact_keeps_dependencies_and_whole_columns():
    refs = tuple(f'schema:u9:{kind}:dbo.{table}{suffix}'
                 for table in ('A', 'B', 'C')
                 for kind, suffix in (('table', ''), ('column', '.ID'), ('column', '.Amount')))
    packet = {'source_catalog_hash': 'catalog', 'source_bundle_hash': 'bundle',
              'observations': [{'observation_id': 'balance-check', 'origin': 'readonly-probe',
                  'collected_at': '2026-10-29', 'scope': 'one organization',
                  'query_sha256': 'a' * 64, 'metrics': {'measurement': 'A differs from B'},
                  'schema_refs': ['schema:u9:column:dbo.A.Amount', 'schema:u9:column:dbo.B.Amount']}]}
    result = observation_dependency_closure(refs, ('schema:u9:table:dbo.A',), packet, 'catalog')
    assert set(result) == {r for r in refs if '.C' not in r}
    assert observation_dependency_closure(refs, ('schema:u9:table:dbo.C',), packet, 'catalog') == tuple(sorted(r for r in refs if '.C' in r))
    with pytest.raises(ValueError, match='catalog'):
        observation_dependency_closure(refs, ('schema:u9:table:dbo.A',), packet, 'other')
    packet['observations'][0]['origin'] = 'model-guess'
    result = observation_dependency_closure(refs, ('schema:u9:table:dbo.A',), packet, 'catalog')
    assert set(result) == {r for r in refs if table_owner(r) == 'schema:u9:table:dbo.A'}


def test_directional_observation_does_not_expand_backwards_through_shared_table():
    refs=tuple(f'schema:u9:{kind}:dbo.{table}{suffix}' for table in ('Head','Customer','Org')
               for kind,suffix in (('table',''),('column','.ID')))
    observations=[]
    for table in ('Head','Customer'):
        observations.append({'observation_id':table,'origin':'readonly-probe',
            'collected_at':'2026-10-29','scope':'DEMO01','query_sha256':'a'*64,
            'metrics':{'measurement':'organization join'},
            'trigger_schema_refs':['schema:u9:table:dbo.'+table],
            'schema_refs':['schema:u9:table:dbo.'+table,'schema:u9:table:dbo.Org']})
    packet={'source_catalog_hash':'catalog','source_bundle_hash':'bundle','observations':observations}
    result=observation_dependency_closure(refs,('schema:u9:table:dbo.Head',),packet,'catalog')
    assert {table_owner(r) for r in result}=={'schema:u9:table:dbo.Head','schema:u9:table:dbo.Org'}
    result=observation_dependency_closure(refs,('schema:u9:table:dbo.Org',),packet,'catalog')
    assert {table_owner(r) for r in result}=={'schema:u9:table:dbo.Org'}
    observations[0]['trigger_schema_refs']=['schema:u9:table:dbo.Customer']
    with pytest.raises(ValueError,match='trigger'):
        observation_dependency_closure(refs,('schema:u9:table:dbo.Head',),packet,'catalog')
