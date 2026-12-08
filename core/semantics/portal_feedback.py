"""Archive frozen HTML revision replies as raw observations, never approvals."""
import hashlib
import json
from pathlib import Path
import re
import tempfile

from .feedback import capture_generation_feedback


def capture_html_feedback(*, database, snapshot_path, expected_sha256, requirement, output):
    """Preserve the exact server snapshot and its reviewed parent identity.

    The standard review archive/lifecycle validates and stores the observation.
    A snapshot is one source record, not a claim that each nested reply was
    authenticated or independently approved. Archival failure stays nonfatal.
    """
    report_id=requirement['report_id']
    input_hash=hashlib.sha256(json.dumps({'requirement':requirement,
        'snapshot_sha256':expected_sha256},sort_keys=True,ensure_ascii=False).encode('utf8')).hexdigest()
    try:
        with Path(snapshot_path).open('rb') as stream:raw=stream.read(64*1024*1024+1)
        if len(raw)>64*1024*1024 or hashlib.sha256(raw).hexdigest()!=expected_sha256:
            raise ValueError('Frozen HTML feedback changed')
        source=json.loads(raw.decode('utf-8-sig'))
        if (source.get('report_id')!=report_id or not requirement.get('parent_revision_id') or
                source.get('revision_id')!=requirement['parent_revision_id']):
            raise ValueError('HTML feedback report or parent binding mismatch')
        if (not isinstance(source.get('task_id'),str) or not re.fullmatch('[a-f0-9]{32}',source['task_id']) or
                not isinstance(source.get('candidate_sha256'),str) or
                not re.fullmatch('[a-f0-9]{64}',source['candidate_sha256']) or
                source.get('automatic_approval') is not False):
            raise ValueError('Frozen HTML feedback needs an explicit reviewed candidate')
        if any(not isinstance(source.get(key),list) or any(not isinstance(row,dict) for row in source[key])
                for key in ('candidate_answers','final_reviews','warning_answers','submissions')):
            raise ValueError('Invalid HTML feedback snapshot collections')
        from report_agent.review.archive import archive_records
        from report_agent.review.feedback_workset import prepare_workset
        with tempfile.TemporaryDirectory(prefix='databoat-html-feedback-') as directory:
            root=Path(directory)
            # The adapter row clearly identifies the snapshot, not a DB row or
            # fabricated human reply. Its payload retains the exact UTF-8 bytes.
            archive=archive_records(root/'archive',report_id,'HTML revision feedback',
                'html-snapshot-'+expected_sha256,'reviews',[{'id':1,
                    'source_format':'portal_frozen_revision_snapshot',
                    'snapshot_sha256':expected_sha256,'payload':raw.decode('utf8')}])
            prepare_workset(archive['directory'],root/'workset',source['candidate_sha256'],source['candidate_sha256'])
            resolution=root/'workset/resolution.json';ledger=json.loads(resolution.read_text(encoding='utf8'))
            pin={'available':True,'observed_sha256':hashlib.sha256(resolution.read_bytes()).hexdigest(),
                'dependency_fingerprints':{entry['source']['path']:{'observed_sha256':entry['source']['sha256']}
                    for entry in ledger['entries']}}
            return capture_generation_feedback(database=database,resolution_path=resolution,
                report_id=report_id,input_hash=input_hash,output=output,pin=pin)
    except Exception:
        # Reuse the same private failure-receipt path; a missing pin is rejected
        # before any source parse or knowledge write. Never expose raw errors.
        return capture_generation_feedback(database=database,resolution_path=snapshot_path,
            report_id=report_id,input_hash=input_hash,output=output,
            pin={'available':False,'observed_sha256':expected_sha256})
