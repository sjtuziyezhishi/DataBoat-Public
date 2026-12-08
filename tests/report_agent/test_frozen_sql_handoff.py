"""Confirmed planning is an authority boundary, not a second field election."""
from copy import deepcopy

from report_agent.requirements.generation import generate_sql
from tests.report_agent.test_requirement_generation import Client, confirmed_candidate


def test_sql_stage_receives_exact_registered_sources_without_private_metadata():
    req, frozen, confirmation = confirmed_candidate()
    before = deepcopy(frozen)
    client = Client(dict(sql='SELECT o.Amount AS amount FROM Synthetic.dbo.Orders AS o',
                         pending=[], implemented_field_ids=['amount']))
    generate_sql(req, frozen, confirmation, client)
    payload = client.calls[0][2]
    assert payload['query_contract'].get('resources') == [dict(
        database='Synthetic', schema='dbo', table='Orders',
        columns=[dict(name='Amount', type='decimal')])], 'Confirmed physical source metadata is missing'
    assert 'PRIVATE' not in str(payload) and 'SENSITIVE' not in str(payload)
    assert 'source_sha256' not in str(payload)
    assert frozen == before


def test_sql_stage_is_instructed_to_compile_the_confirmed_plan_without_reasking_mapping():
    req, frozen, confirmation = confirmed_candidate()
    client = Client(dict(sql='SELECT o.Amount AS amount FROM Synthetic.dbo.Orders AS o',
                         pending=[], implemented_field_ids=['amount']))
    generate_sql(req, frozen, confirmation, client)
    instructions = client.calls[0][1]
    assert 'already confirmed' in instructions
    assert 'do not reopen' in instructions
    assert 'projection_expressions' in instructions
    assert 'resources' in instructions


def test_missing_resource_metadata_is_rejected_before_any_sql_model_call():
    from report_agent.requirements.contracts import artifact_hash
    import pytest
    req, frozen, confirmation = confirmed_candidate()
    frozen['query_contract']['resources'] = []
    frozen['sha256'] = artifact_hash(frozen)
    confirmation['candidate_sha256'] = frozen['sha256']
    confirmation['sha256'] = artifact_hash(confirmation)
    client = Client({})
    with pytest.raises(ValueError, match='registered resources'):
        generate_sql(req, frozen, confirmation, client)
    assert not client.calls


def test_nested_column_metadata_cannot_leak_to_sql_prompt():
    from report_agent.requirements.contracts import artifact_hash
    req, frozen, confirmation = confirmed_candidate()
    frozen['query_contract']['resources'][0]['columns'][0]['private_note'] = 'COLUMN_PRIVATE_VALUE'
    frozen['sha256'] = artifact_hash(frozen)
    confirmation['candidate_sha256'] = frozen['sha256']
    confirmation['sha256'] = artifact_hash(confirmation)
    client = Client(dict(sql='SELECT o.Amount AS amount FROM Synthetic.dbo.Orders AS o',
                         pending=[], implemented_field_ids=['amount']))
    generate_sql(req, frozen, confirmation, client)
    assert 'COLUMN_PRIVATE_VALUE' not in str(client.calls[0][2])
