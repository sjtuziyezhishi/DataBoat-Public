"""Generate an independent v2 deployment from an approved principal directory."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets

from backend_connection_api import private_json
from prepare_backend_policy import private_write
from multi_identity import MultiDirectory


def prepare(directory, output, backend_root, port=8771):
    directory, output, backend_root = Path(directory).absolute(), Path(output).absolute(), Path(backend_root).resolve()
    source = MultiDirectory(directory).entries()
    actors = [m['actor'] for m in source['members'] if m['enabled']]
    if not actors or len({(a['tenant'], a['app']) for a in actors}) != 1:
        raise ValueError('one_application_and_active_members_required')
    if (not 1024 <= port <= 65535 or output.is_symlink() or output.exists()
            or backend_root == output.resolve() or backend_root in output.resolve().parents
            or 'migration' in output.parts):
        raise ValueError('new_independent_output_directory_required')
    output.mkdir(parents=True, mode=0o700)
    os.chmod(output, 0o700)
    principals = [{'actor': actor, 'token': secrets.token_urlsafe(48)} for actor in actors]
    private_write(output / 'directory.json', source)
    private_write(output / 'multi-policy.json', {
        'schema_version': 2, 'directory': 'directory.json', 'backend_root': str(backend_root),
        'database': 'multi-api.sqlite', 'tokens': [{'actor': p['actor'], 'sha256': hashlib.sha256(p['token'].encode()).hexdigest()} for p in principals]})
    private_write(output / 'multi-client.json', {'schema_version': 2, 'url': 'http://127.0.0.1:' + str(port),
                                               'directory': 'directory.json', 'principals': principals})
    private_write(output / 'service.multi.json', {'FEISHU_TENANT_ID': actors[0]['tenant'],
                                                'FEISHU_APP_ID': actors[0]['app'],
                                                'GATEWAY_DB': 'multi-frontend.sqlite',
                                                'BRIDGE_MODE': 'backend-multi', 'BACKEND_API_CONFIG': 'multi-client.json'})
    return {'prepared': True, 'principals': len(actors), 'backend_independent_identity_checked': False,
            'business_request_started': False, 'tokens_printed': False}


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser()
    p.add_argument('--directory', required=True); p.add_argument('--output', required=True)
    p.add_argument('--backend-root', required=True); p.add_argument('--port', type=int, default=8771)
    a = p.parse_args()
    print(json.dumps(prepare(a.directory, a.output, a.backend_root, a.port)))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(json.dumps({'prepared': False, 'error_type': type(error).__name__}))
        raise SystemExit(1)
