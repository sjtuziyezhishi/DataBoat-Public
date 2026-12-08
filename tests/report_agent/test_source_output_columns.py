import pytest
from report_agent.orchestration.codex_factory import _output_columns


@pytest.mark.parametrize('query,expected', [
    ('SELECT SUM(amount) AS 应收金额, customer 客户名称 FROM t', ('应收金额','客户名称')),
    ('SELECT SUM(amount)应收金额, 国家 FROM t', ('应收金额','国家')),
    ('SELECT t.[客户编码], SUM(x) [总额] FROM t', ('客户编码','总额')),
    ('SELECT code, SUM(x) amount FROM t', ('code','amount')),
])
def test_output_contract_preserves_unicode_names(query, expected):
    assert _output_columns(query) == expected


def test_commented_legacy_query_is_not_the_output_contract():
    sql='/* SELECT * FROM obsolete /* nested note */ */\n-- SELECT old FROM removed\nSELECT *, SUM(x) 金额 FROM (SELECT code, x FROM live) a'
    assert set(_output_columns(sql)) == {'code','x','金额'}


def test_comment_markers_in_literals_are_preserved():
    assert _output_columns("SELECT '/* -- */' AS label, [a--b] FROM t") == ('label','a--b')

@pytest.mark.parametrize('query,expected', [
 ('SELECT 1 AS before_value, *, 2 AS after_value FROM (SELECT code, amount FROM t) q', ('before_value','code','amount','after_value')),
 ('SELECT 1 AS before_value, q.*, 2 AS after_value FROM (SELECT code, amount FROM t) q', ('before_value','code','amount','after_value')),
 ('SELECT *, 2 AS ending FROM (SELECT 1 AS first_value, *, 3 AS last_value FROM (SELECT amount FROM t) z) q', ('first_value','amount','last_value','ending')),
])
def test_derived_star_expands_at_its_projection_position(query,expected):
    assert _output_columns(query)==expected


@pytest.mark.parametrize('projection', [
    "'人民币'币种", "N'人民币'币种", "'人民币' 币种",
    "'US''D'[币种]", "''币种",
])
def test_literal_output_alias_is_not_dropped(projection):
    assert _output_columns(f"SELECT {projection}, SUM(amount) total FROM t") == ('币种', 'total')


def test_literal_content_is_not_mistaken_for_alias():
    assert _output_columns("SELECT '人民币币种', code FROM t") == ('code',)
