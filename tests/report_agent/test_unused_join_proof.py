import pytest
from report_agent.migration.unused_join import prove_unused_grouped_left_join

SQL="SELECT code,SUM(amount) total FROM (SELECT r.*, COALESCE(i.income,0) income FROM old r LEFT JOIN (SELECT id,SUM(cash) income FROM receipts WHERE dates<=@dates GROUP BY id) i ON r.id=i.id WHERE r.deleted=0) q GROUP BY code"

def test_unique_unused_join_is_removed_without_changing_sum_expression():
    result=prove_unused_grouped_left_join(SQL,'income')
    assert 'JOIN' not in result['normalized_sql']
    assert 'SUM(amount)' in result['normalized_sql']
    assert result['removed_parameters']==['dates']
    assert result['proof_kind']=='aggregate_input_multiset_preserved'
    assert result['bitwise_float_equivalence_proven'] is False

@pytest.mark.parametrize('sql',[
 SQL.replace('LEFT JOIN','INNER JOIN'),
 SQL.replace('GROUP BY id)','GROUP BY id,cash)'),
 SQL.replace('SUM(amount)','SUM(income)'),
 SQL.replace('r.deleted=0','i.income>0'),
 SQL.replace('r.id=i.id','r.id>i.id'),
 SQL.replace('SELECT id,SUM(cash)','SELECT id%2 AS id,SUM(cash)'),
])
def test_unsafe_join_removal_is_rejected(sql):
    with pytest.raises(ValueError):prove_unused_grouped_left_join(sql,'income')
