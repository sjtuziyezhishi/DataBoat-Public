"""Pinned rule evidence for technical reference review, distinct from approval.

No reviewer name is required for a technical investigation. A name or executable
query alone cannot close a rule; every conclusion binds source, reference and
actual evidence bytes. This verifies the audit record, not the truth of prose.
"""
import hashlib
from pathlib import Path


def audit_semantic_review(review, *, base_dir, source_sha256, reference_sha256, required_rule_ids=None):
    result = {'audit_version': 'semantic-rule-evidence-v1', 'record_valid': False,
              'all_rules_supported': False, 'rules': [], 'errors': [],
              'company_approved': False, 'human_review_claimed': False}
    if (not isinstance(review, dict) or review.get('source_cpt_sha256') != source_sha256
            or review.get('reference_cpt_sha256') != reference_sha256):
        result['errors'].append('source_or_reference_binding_mismatch')
        return result
    if review.get('review_kind') != 'technical_independent':
        result['errors'].append('explicit_technical_review_kind_required')
    rules = review.get('rules')
    if not isinstance(rules, list) or not rules:
        result['errors'].append('explicit_rules_required')
        return result
    seen = set()
    for rule in rules:
        if not isinstance(rule, dict):
            result['errors'].append('invalid_rule_record')
            continue
        rid = rule.get('id'); status = rule.get('status')
        errors = []
        if not isinstance(rid, str) or not rid.strip() or rid in seen:
            errors.append('unique_rule_id_required')
        else:
            seen.add(rid)
        if status not in {'supported', 'conflict', 'unresolved'}:
            errors.append('explicit_rule_status_required')
        if not isinstance(rule.get('rationale'), str) or not rule['rationale'].strip():
            errors.append('rule_rationale_required')
        evidence = rule.get('evidence')
        if not isinstance(evidence, list) or not evidence:
            errors.append('pinned_rule_evidence_required')
        else:
            for item in evidence:
                try:
                    if not isinstance(item, dict): raise ValueError()
                    path = Path(base_dir) / item['file']
                    if path.stat().st_size > 64 * 1024 * 1024: raise ValueError()
                    if hashlib.sha256(path.read_bytes()).hexdigest() != item['sha256']:
                        raise ValueError()
                except (OSError, KeyError, TypeError, ValueError):
                    errors.append('rule_evidence_missing_changed_or_invalid')
        result['rules'].append({'id': rid, 'status': status, 'errors': sorted(set(errors))})
    if (not isinstance(required_rule_ids, list) or not required_rule_ids
            or any(not isinstance(r, str) or not r.strip() for r in required_rule_ids)
            or len(set(required_rule_ids)) != len(required_rule_ids)
            or set(required_rule_ids) != seen):
        result['errors'].append('required_rule_inventory_missing_or_mismatched')
    result['record_valid'] = not result['errors'] and all(not r['errors'] for r in result['rules'])
    result['all_rules_supported'] = result['record_valid'] and all(r['status'] == 'supported' for r in result['rules'])
    return result
