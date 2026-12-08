"""Immutable per-report feedback copies; never writes the collection database."""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import sqlite3


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2).encode('utf8')


def _slug(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,79}', value):
        raise ValueError('Invalid stable archive identifier')
    return value


def _immutable(path, value):
    data = _encoded(value)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != data:
            raise ValueError('Archived identity conflicts with existing content: ' + path.name)
        return False
    # Publish a complete file atomically; concurrent identical imports converge.
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, path)
            return True
        except FileExistsError:
            if path.read_bytes() != data:
                raise ValueError('Concurrent archive conflict')
            return False
    finally:
        Path(temporary).unlink(missing_ok=True)


def archive_records(root, report_id, report_name, source_id, table, rows):
    """Identity is source/table/row-id, not answer text; edits retain history."""
    report_id, source_id = _slug(report_id), _slug(source_id)
    if table not in ('reviews', 'clarifications'):
        raise ValueError('Unknown feedback table')
    if not isinstance(report_name, str) or not report_name.strip():
        raise ValueError('Report name required')
    name = re.sub(r'[\\/<>:"|?*\x00-\x1f]', '_', report_name).strip(' .')[:80]
    folder = Path(root) / (name + '__' + report_id)
    # The registry makes a renamed report explicit rather than creating duplicates.
    identity = {'report_id': report_id, 'report_name': report_name, 'directory': folder.name}
    _immutable(Path(root) / 'registry' / (report_id + '.json'), identity)
    _immutable(folder / 'report.json', identity)
    added = 0
    for row in rows:
        if not isinstance(row, dict) or type(row.get('id')) is not int or row['id'] < 1:
            raise ValueError('Invalid source record identity')
        original = dict(row)
        record = {'format': 'evoquery.feedback-archive.v1', 'report_id': report_id,
                  'source_id': source_id, 'table': table, 'source_record_id': row['id'],
                  'original_sha256': hashlib.sha256(_encoded(original)).hexdigest(),
                  'original': original}
        path = folder / 'records' / (source_id + '--' + table + '--' + str(row['id']) + '.json')
        added += _immutable(path, record)
    return {'report_id': report_id, 'directory': str(folder), 'added': added,
            'records': len(list((folder / 'records').glob('*.json')))}


def sync_sources(root, sources):
    """Read existing stores without changing them; retry safely after interruption."""
    receipts = []
    identities = [s['source_id'] for s in sources]
    if len(identities) != len(set(identities)):
        raise ValueError('Duplicate feedback source registration')
    for source in sources:
        # Explicit registration is stable across site releases and candidate keys.
        db = Path(source['database']).resolve(strict=True)
        site = Path(source['site']).resolve(strict=True)
        connection = sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)
        connection.row_factory = sqlite3.Row
        folder = None
        try:
            connection.execute('BEGIN')
            for table in ('reviews', 'clarifications'):
                if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                    continue
                rows = [dict(row) for row in connection.execute('SELECT * FROM ' + table + ' ORDER BY id')]
                receipt = archive_records(root, source['report_id'], source['report_name'], source['source_id'], table, rows)
                folder = Path(receipt['directory'])
                receipts.append({**receipt, 'source_count': len(rows), 'table': table})
        finally:
            connection.close()
        # Keep the exact displayed questions, not just their hashes.
        if folder:
            for name in ('build-manifest.json', 'review-candidates.json', 'review-questions.json'):
                path = site / name
                if path.is_file():
                    raw = path.read_text(encoding='utf-8-sig')
                    digest = hashlib.sha256(raw.encode('utf8')).hexdigest()
                    _immutable(folder / 'versions' / (name + '--' + digest + '.json'),
                               {'source_id': source['source_id'], 'filename': name, 'content': raw})
            for page in sorted(site.glob('*/index.html')):
                raw = page.read_text(encoding='utf8')
                digest = hashlib.sha256(raw.encode('utf8')).hexdigest()
                _immutable(folder / 'versions' / ('page--' + digest + '.json'),
                           {'source_id': source['source_id'], 'filename': page.relative_to(site).as_posix(), 'content': raw})
            entries = []
            for path in sorted((folder / 'records').glob('*.json')):
                record = json.loads(path.read_text(encoding='utf8'))
                row = record['original']
                try:
                    payload = json.loads(row.get('payload', '{}'))
                except (ValueError, TypeError):
                    payload = {}
                entries.append({'record_file': path.name, 'source_id': record['source_id'],
                                'source_record_id': record['source_record_id'], 'table': record['table'],
                                'candidate': row.get('candidate'), 'cpt_sha256': row.get('cpt_sha256'),
                                'created_at': row.get('created_at'), 'reviewer': payload.get('reviewer'),
                                'audience': payload.get('audience'), 'question_id': payload.get('question_id'),
                                'question_revision': payload.get('question_revision'),
                                'system_test': str(payload.get('reviewer', '')).startswith('SYSTEM_TEST')})
            summary = {'report_id': source['report_id'], 'report_name': source['report_name'],
                       'total_records': len(entries), 'system_test_records': sum(e['system_test'] for e in entries),
                       'automatic_approval': False, 'records': entries}
            data = _encoded(summary)
            if not (folder / 'summary.json').exists() or (folder / 'summary.json').read_bytes() != data:
                fd, temporary = tempfile.mkstemp(dir=folder)
                try:
                    with os.fdopen(fd,'wb') as stream:
                        stream.write(data)
                    os.replace(temporary,folder/'summary.json')
                finally:
                    Path(temporary).unlink(missing_ok=True)
    return receipts
