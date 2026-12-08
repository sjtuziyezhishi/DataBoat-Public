"""Read-only local diagnostics: no ask, resume, model call or credential output."""
import argparse
import json
from pathlib import Path
import sqlite3
import time

from backend_connection_api import private_json
from gateway import Actor
from multi_backend import IndependentBackend
from multi_diagnostics import describe
from multi_identity import MultiDirectory
from result_status import safe_error_code


def main():
    p = argparse.ArgumentParser(); p.add_argument('--policy', required=True)
    args = p.parse_args()
    path = Path(args.policy).absolute()
    policy = private_json(path)
    database = (path.parent / policy['database']).resolve()
    with sqlite3.connect(database.as_uri() + '?mode=ro', uri=True) as db:
        db.row_factory = sqlite3.Row
        available = {r['name'] for r in db.execute('PRAGMA table_info(jobs)')}
        fields = ['id', 'state', 'error'] + [k for k in ('error_type', 'error_stage') if k in available]
        jobs = [dict(r) for r in db.execute('SELECT ' + ','.join(fields) + ' FROM jobs ORDER BY rowid DESC LIMIT 3')]
        states = {r['state']: r['n'] for r in db.execute('SELECT state,COUNT(*) AS n FROM jobs GROUP BY state')}
    directory = MultiDirectory(path.parent / policy['directory'])
    actor = next(Actor(**m['actor']) for m in directory.entries()['members'] if m['enabled'])
    grant = directory.resolve(actor)
    backend = IndependentBackend(path.parent / policy['backend_root'])
    started = time.monotonic()
    try:
        result = backend.diagnose(grant)
    except Exception as error:
        result = {'error': safe_error_code(error), **describe(error, 'backend_import')}
    print(json.dumps({'jobs': jobs, 'job_counts': states, 'readonly_probe': result,
                      'probe_seconds': round(time.monotonic() - started, 3),
                      'business_request_started': False}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(json.dumps({'diagnostic_failed': True, **describe(error, 'child_input')}))
        raise SystemExit(1)
