"""Offline, immutable reference drafts; never confer scoring authorization.

Source alignment is a business proof obligation, not a property established by
XML assembly. Original company references and revised drafts remain distinct.
"""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path
import re
import tempfile

from report_agent.ingestion.finereport_xml import parse_finereport_xml
from report_agent.reporting.original_migration import build_original_migration
from report_agent.reporting.business_scope import inspect_business_scope, compare_template_field_bindings


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def prepare_reference_revision(job_path, output):
    job_path, output = Path(job_path).resolve(), Path(output).resolve()
    if output.exists():
        raise FileExistsError('Reference revision output already exists')
    job = json.loads(job_path.read_text(encoding='utf-8-sig'))
    if job.get('ready_for_scoring') or job.get('inherits_company_approval'):
        raise ValueError('Offline assembly cannot authorize a reference')
    version = job.get('version_id', '')
    if not isinstance(version, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', version):
        raise ValueError('Invalid version identifier')
    cases = job['cases']
    if not cases or len(cases) != job['expected_case_count']:
        raise ValueError('Case count differs from declared version scope')
    ids = [c['case_id'] for c in cases]
    excluded = [c['case_id'] for c in job.get('excluded_cases', [])]
    if (len(ids) != len(set(ids)) or len(excluded) != len(set(excluded)) or
            set(ids) & set(excluded) or any(not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', i) for i in ids)):
        raise ValueError('Duplicate, excluded or invalid case identifier')
    if any(not x.get('reason', '').strip() for x in job.get('excluded_cases', [])):
        raise ValueError('Exclusions require a reason')
    staged = []
    records = []
    # Validate all cases before producing even a partial output directory.
    for case in cases:
        def read_pinned(key, hash_key):
            path = (job_path.parent / case[key]).resolve()
            raw = path.read_bytes()
            if _sha(raw) != case[hash_key]:
                raise ValueError('Pinned input changed: ' + case['case_id'])
            return raw
        source = read_pinned('source_cpt', 'source_sha256')
        original = read_pinned('original_reference_cpt', 'original_reference_sha256')
        if not case.get('requirements') or not isinstance(case.get('unresolved'), list):
            raise ValueError('Requirements and explicit unresolved list required')
        rows = case['datasets']
        names = [row['name'] for row in rows]
        if len(names) != len(set(names)):
            raise ValueError('Duplicate dataset revision')
        sqls, connections, files, changes = {}, {}, {}, []
        for n, row in enumerate(rows, 1):
            if not row.get('change_reason', '').strip():
                raise ValueError('Every dataset needs a change or retention reason')
            raw = (job_path.parent / row['sql_file']).resolve().read_bytes()
            sqls[row['name']] = raw.decode('utf-8-sig')
            connections[row['name']] = row['connection']
            filename = f'queries/{n:03}.sql'
            files[filename] = raw
            changes.append({'name': row['name'], 'sql_file': filename,
                            'sql_sha256': _sha(raw), 'connection': row['connection'],
                            'change_reason': row['change_reason']})
        draft = build_original_migration(source, sqls, connections)
        # Parse only: this never instantiates CPT hooks or executes a query.
        parse_finereport_xml(draft)
        files.update({'source-u8.cpt': source, 'original-company-u9.cpt': original,
                      'reference-draft.cpt': draft})
        inventory = json.dumps(inspect_business_scope(source), ensure_ascii=False,
                               indent=2).encode('utf8')
        files['template-dependencies.json'] = inventory
        correspondence=json.dumps(compare_template_field_bindings(source,original),ensure_ascii=False,
                                  indent=2).encode('utf8')
        files['company-template-correspondence.json']=correspondence
        record = {'case_id': case['case_id'], 'status': 'assembled_not_validated',
                  'ready_for_scoring': False, 'inherits_company_approval': False,
                  'source_sha256': _sha(source), 'original_reference_sha256': _sha(original),
                  'draft_sha256': _sha(draft), 'template': 'source_u8_preserved',
                  'datasets': changes, 'requirements': case['requirements'],
                  'scoring_contract': case.get('scoring_contract', {'state': 'not_declared'}),
                  'template_dependency_inventory': {'file': 'template-dependencies.json',
                                                    'sha256': _sha(inventory),
                                                    'state': 'static_not_business_validated'},
                  'company_template_correspondence': {'file':'company-template-correspondence.json',
                      'sha256':_sha(correspondence),'state':'layout_hints_not_semantic_proof'},
                  'unresolved': case['unresolved'],
                  'independent_business_validation': 'not_performed'}
        files['revision.json'] = json.dumps(record, ensure_ascii=False, indent=2).encode('utf-8')
        staged.append((case['case_id'], files))
        records.append(record)
    result = {'schema_version': 1, 'version_id': version, 'job_sha256': _sha(job_path.read_bytes()),
              'ready_for_scoring': False, 'database_executions': 0, 'model_calls': 0,
              'excluded_cases': job.get('excluded_cases', []), 'case_count': len(records), 'cases': records}
    output.parent.mkdir(parents=True, exist_ok=True)
    bundled_job = deepcopy(job)
    for case in bundled_job['cases']:
        cid = case['case_id']
        case['source_cpt'] = cid + '/source-u8.cpt'
        case['original_reference_cpt'] = cid + '/original-company-u9.cpt'
        for n, row in enumerate(case['datasets'], 1):
            row['sql_file'] = f'{cid}/queries/{n:03}.sql'
    bundled_job_raw = json.dumps(bundled_job, ensure_ascii=False, indent=2).encode('utf-8')
    result['bundled_job_sha256'] = _sha(bundled_job_raw)
    with tempfile.TemporaryDirectory(prefix='.reference-revision-', dir=output.parent) as scratch:
        stage = Path(scratch) / 'version'
        stage.mkdir()
        for case_id, files in staged:
            for name, raw in files.items():
                path = stage / case_id / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(raw)
        (stage / 'manifest.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        (stage / 'job.json').write_bytes(bundled_job_raw)
        (stage / 'original-job.json').write_bytes(job_path.read_bytes())
        # Refuse a concurrent publication instead of merging it into this one.
        if output.exists():
            raise FileExistsError('Reference revision output appeared during assembly')
        stage.rename(output)
    return result
