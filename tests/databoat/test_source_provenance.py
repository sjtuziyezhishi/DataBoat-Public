import hashlib
import json
from pathlib import Path

def test_imported_public_files_match_portable_provenance():
    root = Path(__file__).resolve().parents[2]
    manifest = json.loads((root/'docs/SOURCE_FILES.json').read_text(encoding='utf-8'))
    assert manifest['normalization'] == 'utf8-crlf-to-lf; binary-raw'
    for record in manifest['files']:
        data = (root/record['path']).read_bytes()
        try:
            data.decode('utf-8')
        except UnicodeDecodeError:
            pass
        else:
            data = data.replace(b'\r\n', b'\n')
        assert hashlib.sha256(data).hexdigest() == record.get('current_sha256',record['sha256']), record['path']
