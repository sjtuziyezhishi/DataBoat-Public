"""Output discovery accepts authored aliases without relaxing field contracts."""
import pytest

from report_agent.orchestration.codex_factory import _output_columns, _validate_output_contract


@pytest.mark.parametrize('projection', [
    'cInvCode = i.Code', '[cInvCode] = i.Code',
    'i.Code AS "cInvCode"', 'i.Code "cInvCode"',
])
def test_authored_alias_is_not_reported_missing(projection):
    candidate = 'SELECT TOP(10) ' + projection + ' FROM dbo.Item i'
    assert _output_columns(candidate, preserve_case=True) == ('cInvCode',)
    _validate_output_contract('SELECT cInvCode FROM legacy', candidate)


@pytest.mark.parametrize('projection,expected', [
    ('"cInvCode"', 'cInvCode'),
    ('i."cInvCode"', 'cInvCode'),
    ('i."Code" "cInvCode"', 'cInvCode'),
    ('i.Code AS [a]]b]', 'a]b'),
    ('i.Code AS [a]]]', 'a]'),
    ('i.Code AS [a]],b]', 'a],b'),
    ('[a]],b]', 'a],b'),
    ('"a""b"', 'a"b'),
    ('i.Code AS "a""b"', 'a"b'),
    ('i.Code AS "a"",b"', 'a",b'),
])
def test_quoted_and_escaped_output_identifiers(projection, expected):
    query = 'SELECT TOP(10) ' + projection + ' FROM dbo.Item i'
    assert _output_columns(query, preserve_case=True) == (expected,)


def test_chained_cte_star_retains_enclosing_definitions():
    query = ('WITH a AS (SELECT i.Code AS cInvCode FROM dbo.Item i), '
             'b AS (SELECT a.* FROM a), c AS (SELECT * FROM b) '
             'SELECT TOP(10) c.* FROM c')
    assert _output_columns(query, preserve_case=True) == ('cInvCode',)
    _validate_output_contract('SELECT cInvCode FROM legacy', query)


def test_derived_star_inside_cte_retains_enclosing_definitions():
    query = ('WITH a AS (SELECT i.Code AS cInvCode FROM dbo.Item i), '
             'b AS (SELECT d.* FROM (SELECT * FROM a) d) SELECT * FROM b')
    assert _output_columns(query, preserve_case=True) == ('cInvCode',)


@pytest.mark.parametrize('query', [
    'WITH a AS (SELECT * FROM a) SELECT * FROM a',
    'WITH a AS (SELECT * FROM b), b AS (SELECT * FROM a) SELECT * FROM b',
    'WITH a AS (SELECT * FROM dbo.Item) SELECT * FROM a',
    'SELECT * FROM dbo.Item',
    'WITH Item AS (SELECT Code FROM dbo.Other) SELECT * FROM dbo.Item',
])
def test_cyclic_or_unknown_physical_star_fails_closed(query):
    with pytest.raises(ValueError, match='star|cyclic'):
        _output_columns(query)
