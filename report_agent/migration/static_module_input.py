"""Optional pinned source-module metadata for the formal generation job.

Only hashes/status enter run controls. Captured definitions stay private and are
parsed offline by the structural whitelist; absence never suppresses CPT delivery.
"""
from pathlib import Path
import hashlib
import json
import re

from report_agent.evidence.schema_scope import live_schema_contract, model_record_catalog
from report_agent.evidence.static_modules import prepare_static_module_evidence, _relative_capture


def _observed(path, limit):
    try:
        with path.open('rb') as stream:
            raw = stream.read(limit+1)
        if len(raw) > limit:
            return None, {'state': 'over_budget', 'prefix_sha256': hashlib.sha256(raw).hexdigest()}
        return raw, {'state': 'readable', 'sha256': hashlib.sha256(raw).hexdigest()}
    except OSError:
        return None, {'state': 'unavailable'}


def snapshot_static_module_input(config, base):
    if config is None:
        return None
    if (not isinstance(config, dict) or set(config) != {'manifest_file', 'manifest_sha256', 'target_identity'}
            or not isinstance(config['manifest_file'], str) or not config['manifest_file']
            or not isinstance(config['manifest_sha256'], str)
            or not re.fullmatch('[a-f0-9]{64}', config['manifest_sha256'])
            or not isinstance(config['target_identity'], dict)
            or set(config['target_identity']) != {'database', 'endpoint'}
            or any(not isinstance(value, str) or not value or len(value) > 255
                   or any(ord(c) < 32 for c in value) for value in config['target_identity'].values())):
        raise ValueError('Invalid static module evidence job configuration')
    path = (Path(base)/config['manifest_file']).resolve()
    raw, manifest_state = _observed(path, 65536)
    result = {'manifest': manifest_state, 'captures': []}
    if raw is None:
        return result
    try:
        value = json.loads(raw.decode('utf-8-sig'))
        modules = value.get('modules') if isinstance(value, dict) else None
        if not isinstance(modules, list) or not 1 <= len(modules) <= 20:
            raise ValueError('Invalid module list')
        for position, spec in enumerate(modules):
            capture = _relative_capture(path.parent, spec['capture_file'])
            _, observed = _observed(capture, 1048576)
            result['captures'].append({'position': position, **observed})
    except (ValueError, TypeError, KeyError, OSError, UnicodeError, RecursionError):
        result['capture_inventory_state'] = 'unavailable_or_invalid'
    return result


def dataset_static_module_evidence(config, base, index, candidates, *, table_budget=20, max_schema_records=5000):
    if config is None:
        return None, None
    try:
        catalog = model_record_catalog(index, candidates.schema_refs)
        contract = live_schema_contract(catalog, candidates.schema_refs)
        if not contract:
            raise ValueError('Static modules require live metadata provenance')
        bundle = prepare_static_module_evidence(Path(base)/config['manifest_file'],
            expected_manifest_sha256=config['manifest_sha256'], record_catalog=catalog,
            selected_schema_refs=candidates.schema_refs, source_catalog_hash=contract['source_catalog_hash'],
            target_identity=config['target_identity'], table_budget=table_budget, max_schema_records=max_schema_records)
        return bundle, static_module_summary(bundle)
    except (ValueError, TypeError, KeyError, AttributeError, OSError, UnicodeError, RecursionError) as error:
        return None, {'state': 'unavailable', 'error_type': type(error).__name__, 'business_verified': False}


def static_module_summary(bundle):
    if bundle is None:
        return {'state':'unavailable','business_verified':False}
    return {'state':bundle['state'],'bundle_sha256':bundle['bundle_sha256'],
        'fact_count':len(bundle['facts']),'module_count':len(bundle['modules']),
        'structure_record_count':bundle['structure_record_count'],'business_verified':False}
