"""Audit explicit one-to-one business lineage records, without executing SQL.

Hashes and coverage make an investigation reproducible. They cannot establish
the truth of its explanations: independent technical review remains necessary.
Physical tables need not match, and historical U8/U9 row values may differ.
"""
import hashlib
from pathlib import Path


DIMENSIONS = ('source_target_path', 'parameter_entities', 'organization_scope',
              'filters', 'joins', 'row_grain', 'calculations', 'types_units_nulls')


def audit_migration_chains(contract, *, base_dir, source_sha256, reference_sha256,
                           source_datasets, target_datasets, required_fields, reference_fields):
    result = {'contract_version': 'one-to-one-migration-chain-v1', 'contract_complete': False,
              'errors': [], 'chains': [], 'company_approved': False,
              'business_equivalence_automatically_proven': False}
    errors = result['errors']
    if (not isinstance(contract, dict) or contract.get('schema_version') != 1 or
            contract.get('source_cpt_sha256') != source_sha256 or
            contract.get('reference_cpt_sha256') != reference_sha256):
        errors.append('contract_missing_or_artifact_binding_mismatch')
        return result
    if (len(source_datasets) != len(set(source_datasets)) or
            len(target_datasets) != len(set(target_datasets))):
        errors.append('duplicate_dataset_inventory')
    if not source_datasets or not target_datasets:
        errors.append('empty_dataset_inventory')
    if set(required_fields) - set(source_datasets) or set(reference_fields) - set(target_datasets):
        errors.append('field_inventory_outside_dataset_inventory')
    chains = contract.get('chains')
    if not isinstance(chains, list) or not chains:
        errors.append('explicit_chain_inventory_required')
        return result

    def check_proof(proof):
        problems = []
        if not isinstance(proof, dict):
            return ['invalid_rule']
        if proof.get('status') != 'supported':
            problems.append('rule_conflict_or_unresolved')
        for name in ('source_rule', 'target_rule', 'rationale'):
            if not isinstance(proof.get(name), str) or not proof[name].strip():
                problems.append('explicit_' + name + '_required')
        pins = proof.get('evidence')
        if not isinstance(pins, list) or not pins:
            problems.append('pinned_rule_evidence_required')
        else:
            for pin in pins:
                try:
                    path = Path(base_dir) / pin['file']
                    if path.stat().st_size > 64 * 1024 * 1024:
                        raise ValueError()
                    if hashlib.sha256(path.read_bytes()).hexdigest() != pin['sha256']:
                        raise ValueError()
                except (OSError, KeyError, TypeError, ValueError):
                    problems.append('evidence_missing_changed_or_invalid')
        return sorted(set(problems))

    sources, targets = [], []
    for chain in chains:
        if not isinstance(chain, dict):
            errors.append('invalid_chain_record')
            continue
        source, target = chain.get('source_dataset'), chain.get('target_dataset')
        if not all(isinstance(v, str) and v.strip() for v in (source, target)):
            errors.append('invalid_dataset_mapping')
            continue
        sources.append(source); targets.append(target)
        issues = []
        dimensions = chain.get('dimensions', {})
        if not isinstance(dimensions, dict):
            dimensions = {}
        for dimension in DIMENSIONS:
            for error in check_proof(dimensions.get(dimension)):
                issues.append(dimension + ':' + error)
        fields = chain.get('fields')
        mapped_source, mapped_target = [], []
        if not isinstance(fields, list):
            fields = []
            issues.append('field_mapping_inventory_required')
        for field in fields:
            if not isinstance(field, dict):
                issues.append('invalid_field_mapping')
                continue
            a, b = field.get('source_field'), field.get('target_field')
            mapped_source.append(a); mapped_target.append(b)
            issues.extend('field:' + e for e in check_proof(field))
        # Exact inventories prevent quietly dropping a hard U8 requirement or
        # adding a new U9 demand. One chain may still contain multiple JOINs.
        if (any(not isinstance(v, str) or not v for v in mapped_source + mapped_target) or
                len(mapped_source) != len(set(v for v in mapped_source if isinstance(v, str))) or
                len(mapped_target) != len(set(v for v in mapped_target if isinstance(v, str))) or
                set(v for v in mapped_source if isinstance(v, str)) != set(required_fields.get(source, [])) or
                set(v for v in mapped_target if isinstance(v, str)) != set(reference_fields.get(target, []))):
            issues.append('source_or_reference_field_coverage_mismatch')
        result['chains'].append({'source_dataset': source, 'target_dataset': target,
                                  'errors': sorted(set(issues))})
    if (any(not isinstance(v, str) or not v for v in sources + targets) or
            len(sources) != len(set(v for v in sources if isinstance(v, str))) or
            len(targets) != len(set(v for v in targets if isinstance(v, str))) or
            set(v for v in sources if isinstance(v, str)) != set(source_datasets) or
            set(v for v in targets if isinstance(v, str)) != set(target_datasets)):
        errors.append('dataset_chains_not_one_to_one_and_complete')
    result['contract_complete'] = not errors and all(not c['errors'] for c in result['chains'])
    return result
