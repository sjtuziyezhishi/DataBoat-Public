"""Private generation feedback capture; raw observations never grant approval.

Receipts belong to mutable run metadata, outside frozen generation controls.
The caller must finish input/resume validation and establish its output first.
"""
import hashlib
import json
import tempfile
import uuid
from pathlib import Path


def _capture_pinned_feedback(database, resolution_path, report_id, pin):
    # Use the already validated bytes, checked again at the write boundary.
    # Lifecycle capture validates every record before its SQLite transaction.
    from report_agent.knowledge.lifecycle import capture_feedback, _read_ref
    from .store import KnowledgeStore

    path = Path(resolution_path).resolve()
    if not pin or pin.get('available') is not True:
        raise ValueError('Declared feedback input unavailable for capture')
    with path.open('rb') as stream:
        raw = stream.read(64*1024*1024+1)
    if len(raw) > 64*1024*1024 or hashlib.sha256(raw).hexdigest() != pin['observed_sha256']:
        raise ValueError('Feedback input changed after validation')
    ledger = json.loads(raw.decode('utf-8-sig'))
    if ledger.get('report_id') != report_id:
        raise ValueError('Feedback capture report identity mismatch')
    sources = {}
    for entry in ledger['entries']:
        ref = entry['source']
        data = _read_ref(path.parent, ref)
        expected = pin['dependency_fingerprints'].get(ref['path'], {})
        if hashlib.sha256(data).hexdigest() != expected.get('observed_sha256'):
            raise ValueError('Feedback source changed after validation')
        sources[ref['path']] = data
    if not Path(database).is_file():
        raise ValueError('Declared knowledge database unavailable for capture')
    with tempfile.TemporaryDirectory(prefix='databoat-feedback-capture-') as directory:
        root = Path(directory)
        snapshot = root/path.name
        snapshot.write_bytes(raw)
        snapshot.chmod(0o600)
        for name, data in sources.items():
            target = root/name
            if target == snapshot:
                raise ValueError('Feedback source collides with resolution metadata')
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod(0o600)
        return capture_feedback(KnowledgeStore(database), snapshot)


def capture_generation_feedback(*, database, resolution_path, report_id, input_hash, output, pin):
    """Record one locked, immutable attempt; storage failure is visible, nonfatal.

    Only an explicitly live generation caller invokes this function. No rule
    proposal, promotion, SQL execution or model access occurs here. Retrying the
    same original records uses lifecycle's content-addressed observations.
    """
    from report_agent.requirements.workflow import _lock
    from report_agent.review.archive import _immutable

    directory = Path(output)/'feedback-capture'
    receipt = {'format':'databoat.feedback-capture.v1', 'report_id':report_id,
        'input_hash':input_hash, 'database':str(database),
        'resolution_sha256':pin.get('observed_sha256') if pin else None,
        'automatic_approval':False, 'scope':'raw_feedback_observations_only'}
    target = None
    try:
        directory.mkdir(exist_ok=True, mode=0o700)
        with _lock(directory/'capture.lock'):
            attempt = len(list(directory.glob('attempt-[0-9]*.json')))+1
            receipt['attempt'] = attempt
            target = directory/f'attempt-{attempt:03d}.json'
            try:
                rows = _capture_pinned_feedback(database, resolution_path, report_id, pin)
                receipt.update(state='captured', observation_sha256s=sorted(row['sha256'] for row in rows))
            except Exception as error:
                receipt.update(state='failed', error_type=type(error).__name__)
            _immutable(target, receipt)
    except Exception as error:
        # A lock or receipt-storage failure must remain visible to the Manager
        # while the caller still delivers the valid complete template.
        receipt.update(state='failed', receipt_error_type=type(error).__name__)
        target = directory/('attempt-error-'+uuid.uuid4().hex+'.json')
        try:
            _immutable(target, receipt)
        except Exception as write_error:
            receipt['receipt_error_type'] = type(write_error).__name__
            target = None
    return {**receipt, 'receipt_file':str(target) if target else None}
