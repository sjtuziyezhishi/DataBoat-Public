import hashlib
from copy import deepcopy

import pytest

from report_agent.evaluation.migration_chain import audit_migration_chains, DIMENSIONS


def contract(tmp_path):
    evidence = tmp_path / 'evidence.txt'
    evidence.write_text('Independent source/target rule investigation; synthetic test only.')
    pin = {'file': 'evidence.txt', 'sha256': hashlib.sha256(evidence.read_bytes()).hexdigest()}
    proof = {'status': 'supported', 'source_rule': 'source rule',
             'target_rule': 'target rule', 'rationale': 'same business demand', 'evidence': [pin]}
    return {'schema_version': 1, 'source_cpt_sha256': 'source', 'reference_cpt_sha256': 'target',
            'chains': [{'source_dataset': 'old', 'target_dataset': 'new',
                        'dimensions': {key: deepcopy(proof) for key in DIMENSIONS},
                        'fields': [{'source_field': 'amount', 'target_field': 'balance', **deepcopy(proof)}]}]}


def audit(c, tmp_path, **kw):
    return audit_migration_chains(c, base_dir=tmp_path, source_sha256='source', reference_sha256='target',
        source_datasets=['old'], target_datasets=['new'], required_fields={'old': ['amount']},
        reference_fields={'new': ['balance']}, **kw)


def test_complete_pinned_record_is_auditable_but_not_automatic_business_proof(tmp_path):
    result = audit(contract(tmp_path), tmp_path)
    assert result['contract_complete']
    assert not result['business_equivalence_automatically_proven']
    assert not result['company_approved']


@pytest.mark.parametrize('mutation', ['missing_chain', 'duplicate_target', 'missing_field', 'missing_scope',
    'conflict', 'unknown', 'changed_pin', 'wrong_identity', 'unscored_field', 'extra_chain'])
def test_scores_or_named_reviewers_cannot_hide_incomplete_chain(tmp_path, mutation):
    c = contract(tmp_path)
    chain = c['chains'][0]
    if mutation == 'missing_chain': c['chains'] = []
    if mutation == 'duplicate_target': c['chains'].append(deepcopy(chain))
    if mutation == 'missing_field': chain['fields'] = []
    if mutation == 'missing_scope': chain['dimensions'].pop('organization_scope')
    if mutation == 'conflict': chain['dimensions']['filters']['status'] = 'conflict'
    if mutation == 'unknown': chain['dimensions']['joins']['status'] = 'unresolved'
    if mutation == 'changed_pin': (tmp_path / 'evidence.txt').write_text('changed')
    if mutation == 'wrong_identity': c['reference_cpt_sha256'] = 'other'
    if mutation == 'unscored_field': chain['fields'][0]['target_field'] = 'not_in_reference'
    if mutation == 'extra_chain': c['chains'].append({**deepcopy(chain), 'source_dataset': 'extra'})
    c.update(reviewer='Named reviewer', score=100)
    assert not audit(c, tmp_path)['contract_complete']


def test_duplicate_dataset_inventories_are_not_silently_collapsed(tmp_path):
    c = contract(tmp_path)
    result = audit_migration_chains(c, base_dir=tmp_path, source_sha256='source', reference_sha256='target',
        source_datasets=['old', 'old'], target_datasets=['new'], required_fields={'old': ['amount']},
        reference_fields={'new': ['balance']})
    assert not result['contract_complete']


def test_malformed_dataset_mapping_is_a_diagnostic_not_a_crash(tmp_path):
    c = contract(tmp_path)
    c['chains'][0]['source_dataset'] = ['old']
    assert not audit(c, tmp_path)['contract_complete']
