"""Registered, repeatable review builds without creating duplicate publications."""
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
from .archive import archive_records, _slug
from .site import build_review_site, _file


def _runtime_scope(path, sha):
    """Approval/pause state is mutable; candidate identity must still match."""
    value=json.loads(path.read_text(encoding='utf8'))
    if value.get('current_cpt_sha256')!=sha:
        raise ValueError('Existing runtime scope belongs to a different candidate')


def build_registered_site(config_path, output, archive_root, report_id, report_name, adopt_existing=False):
    config_path = Path(config_path).resolve()
    root = Path(archive_root).resolve()
    report_id = _slug(report_id)
    config = json.loads(config_path.read_text(encoding='utf-8-sig'))
    files = [config['candidate_cpt']] + [r['screenshot'] for r in config['reports'] if r.get('screenshot')]
    files += [a['path'] for a in config.get('attachments', [])]
    hashes = {name: hashlib.sha256(_file(config_path.parent, name, {'.cpt','.png','.jpg','.jpeg','.zip','.txt','.md','.pdf'}).read_bytes()).hexdigest() for name in files}
    # Rendering changes create a new presentation version, never duplicate answers.
    renderer = Path(__file__).with_name('site.py').read_bytes()
    for asset in sorted(Path(__file__).with_name('assets').iterdir()):
        if asset.is_file():
            renderer += asset.read_bytes()
    fingerprint = hashlib.sha256(json.dumps({'config': config, 'files': hashes, 'renderer': hashlib.sha256(renderer).hexdigest()}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    root.mkdir(parents=True, exist_ok=True)
    # SQLite serializes concurrent builds; its lock is released even after a crash.
    connection = sqlite3.connect(root / 'publication-registry.sqlite3', timeout=30)
    try:
        connection.execute('CREATE TABLE IF NOT EXISTS publications(report_id TEXT,fingerprint TEXT,path TEXT,PRIMARY KEY(report_id,fingerprint))')
        connection.execute('BEGIN IMMEDIATE')
        archive_records(root,report_id,report_name,'publication-registry','reviews',[])
        existing = connection.execute('SELECT path FROM publications WHERE report_id=? AND fingerprint=?', (report_id, fingerprint)).fetchone()
        if existing:
            site = Path(existing[0])
            manifest = json.loads((site / 'build-manifest.json').read_text(encoding='utf8'))
            for name, sha in manifest['files'].items():
                path = (site / name).resolve()
                if name=='delivery-scope.json':
                    _runtime_scope(path,manifest['candidate_sha256'])
                    continue
                if not path.is_relative_to(site.resolve()) or hashlib.sha256(path.read_bytes()).hexdigest() != sha:
                    raise ValueError('Existing publication needs repair; refusing duplicate build')
            return {'reused': True, 'output': str(site), 'report_id': report_id, 'fingerprint': fingerprint}
        if adopt_existing:
            with tempfile.TemporaryDirectory() as temporary:
                result = build_review_site(config_path,Path(temporary)/'expected')
                for name, sha in result['files'].items():
                    path = (Path(output).resolve()/name).resolve()
                    if name=='delivery-scope.json':
                        _runtime_scope(path,result['candidate_sha256'])
                        continue
                    if name.endswith('.json') and path.is_file():
                        expected=Path(temporary)/'expected'/name
                        if json.loads(path.read_text(encoding='utf-8-sig'))==json.loads(expected.read_text(encoding='utf8')):
                            continue
                    if not path.is_relative_to(Path(output).resolve()) or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=sha:
                        raise ValueError('Existing site differs from registered input: '+name+'; no files changed')
        else:
            result = build_review_site(config_path, output)
        connection.execute('INSERT INTO publications VALUES(?,?,?)', (report_id, fingerprint, str(Path(output).resolve())))
        connection.commit()
        return {**result, 'reused': False, 'output': str(Path(output).resolve()), 'report_id': report_id, 'fingerprint': fingerprint}
    finally:
        connection.close()
