"""Replay a pinned evaluator programme only on an already-running local scratch.

Default is offline preflight. --live provisions restricted disposable job objects
on the independent local instance; it never starts/restarts any service and never
connects to a company database. Job files and all output must remain private.
"""
import argparse
from datetime import date, datetime
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from report_agent.ingestion.cpt import parse_cpt
from report_agent.evaluation.scratch_control import compile_control_program
from report_agent.evaluation.scratch_control_runtime import execute_control_program, _context, _session_options
from report_agent.evaluation.scratch_jobs import scratch_job, _prepare_snapshots
from report_agent.evaluation.scratch_snapshots import compile_snapshot


def _read(path, digest):
    path = Path(path)
    if path.is_symlink() or not path.is_file(): raise ValueError('Pinned regular private input file required')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest: raise ValueError('Private input fingerprint mismatch')
    return raw


def _path(base, value):
    return (base / value).absolute()


def preflight(job, base):
    source_path = _path(base, job['source_cpt'])
    _read(source_path, job['source_sha256'])
    source = parse_cpt(source_path)
    if source.sha256 != job['source_sha256']: raise ValueError('Source CPT changed during preflight')
    datasets = [d for d in source.datasets if d.name == job['dataset'] and d.kind == 'sql']
    if len(datasets) != 1: raise ValueError('Exactly one pinned source SQL dataset required')
    snapshots = []
    for item in job['snapshots']:
        raw = _read(_path(base, item['file']), item['sha256'])
        packet = json.loads(raw)
        cap = item.get('max_rows', 2000)
        if type(cap) is not int or not 1 <= cap <= 2000: raise ValueError('Unchanged finite per-snapshot row budget required')
        snapshots.append(compile_snapshot(raw, expected_sha256=item['sha256'], source_id=packet['source_id'],
            context=packet['context'], table=item['table'], max_rows=cap))
    snapshots = _prepare_snapshots(snapshots)
    context_raw = _read(_path(base, job['source_context_file']), job['source_context_sha256'])
    context_packet, context, clock = _context(context_raw, job['source_context_sha256'])
    if job.get('source_options_file'):
        options=_read(_path(base,job['source_options_file']),job['source_options_sha256'])
        _session_options(options,job['source_options_sha256'],context_packet)
    for snapshot in snapshots:
        origin = snapshot['context'].get('local_context', snapshot['context']).get('identity', {})
        if any(not origin.get(k) or origin[k] != context_packet['identity'].get(k) for k in ('database','profile_id','identity_mode')):
            raise ValueError('Pinned snapshot and source-context identities differ')
    plan = compile_control_program(datasets[0].query, parameters=job['parameters'],
                                  input_tables=[p['table'] for p in snapshots], object_bindings=job['object_bindings'])
    instance = job['scratch_instance']
    if instance.get('host') != '127.0.0.1' or type(instance.get('port')) is not int or not 1024 <= instance['port'] <= 65535:
        raise ValueError('Explicit independent local scratch listener required')
    if instance['port'] == 1433 or instance.get('autostart') is not False:
        raise ValueError('Dedicated nondefault scratch listener without autostart required')
    return datasets[0].query, snapshots, context_raw, context, plan


def _json_value(value):
    if value is None or isinstance(value, (str, int, bool)): return value
    if isinstance(value, float): return {'physical_python_type': 'float', 'ieee_hex': value.hex()}
    if isinstance(value, bytes): return {'physical_python_type': 'bytes', 'hex': value.hex().upper()}
    if isinstance(value, Decimal): return {'physical_python_type': 'decimal', 'exact': str(value)}
    if isinstance(value, (date, datetime)): return {'physical_python_type': type(value).__name__, 'iso': value.isoformat()}
    if isinstance(value, dict): return {k: _json_value(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)): return [_json_value(v) for v in value]
    # pyodbc.Row implements sequence protocol but is not a tuple subclass.
    if type(value).__module__ == 'pyodbc' and type(value).__name__ == 'Row': return [_json_value(v) for v in value]
    raise ValueError('Unsupported result serialization type')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job', type=Path, required=True)
    parser.add_argument('--live', action='store_true')
    args = parser.parse_args(argv)
    path = args.job.resolve();job = json.loads(path.read_text(encoding='utf-8-sig'))
    query, snapshots, context_raw, context, plan = preflight(job, path.parent)
    if not args.live:
        print(json.dumps({'state': 'offline_preflight_passed', 'source_statement_count': plan['statement_count'],
            'snapshot_count': len(snapshots), 'snapshot_rows': sum(len(p['rows']) for p in snapshots),
            'dynamic_count': plan['dynamic_count'], 'program_executed': False, 'business_correctness_verified': False}))
        return 0
    output = _path(path.parent, job['output'])
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    instance = job['scratch_instance'];result = None;admin = None;cleanup_complete=False;deferred=None
    try:
        import pyodbc
        credentials_path = _path(path.parent, instance['admin_credentials_file'])
        if credentials_path.is_symlink() or not credentials_path.is_file(): raise ValueError('Private local scratch credential file required')
        if os.name != 'nt' and credentials_path.stat().st_mode & 0o077: raise ValueError('Scratch credential file must be mode0600')
        credentials = json.loads(credentials_path.read_text())
        if credentials.get('user', 'sa') != 'sa' or not isinstance(credentials.get('password'), str) or not credentials['password']:
            raise ValueError('Existing isolated scratch administrator credential required')
        def connect(login, password, database, autocommit):
            # Neither this connection string nor secret values enter receipts.
            return pyodbc.connect('DRIVER={ODBC Driver 18 for SQL Server};SERVER=127.0.0.1,' + str(instance['port'])
                + ';DATABASE={' + database.replace('}', '}}') + '};UID={' + login.replace('}', '}}') + '};PWD={' + password.replace('}', '}}') + '}'
                + ';Encrypt=yes;TrustServerCertificate=yes;', autocommit=autocommit, timeout=15)
        admin = connect('sa', credentials['password'], 'master', True)
        with scratch_job(admin, lambda database, user, password: connect(user, password, database, False),
                         snapshots=snapshots, port=instance['port'], database_collation=context['database_collation']) as work:
            try:
                result = execute_control_program(work, query, parameters=job['parameters'], object_bindings=job['object_bindings'],
                snapshots=snapshots, source_context_raw=context_raw, source_context_sha256=job['source_context_sha256'],
                max_rows=job.get('max_rows', 2000), timeout=job.get('timeout_seconds', 120),
                source_options_raw=_read(_path(path.parent,job['source_options_file']),job['source_options_sha256']) if job.get('source_options_file') else None,
                source_options_sha256=job.get('source_options_sha256'))
            except Exception as error:deferred=error
        cleanup_complete=True
        if deferred is not None:raise deferred
        result.update(scratch_job_cleaned=True, source_cpt_sha256=job['source_sha256'], dataset=job['dataset'],
                      job_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), benchmark_score=None,
                      benchmark_comparison_performed=False, human_approved=False)
        (output / 'result.json').write_text(json.dumps(_json_value(result), ensure_ascii=False, indent=2), encoding='utf8')
        print(json.dumps({'state': result['state'], 'output_count': len(result['outputs']),
            'scratch_job_cleaned': True, 'company_program_executed': False, 'benchmark_score': None}))
        return 0
    except Exception as error:
        # Preserve a failure receipt without exposing connection diagnostics or
        # declaring partial/early-return output equivalent to an empty result.
        receipt = {'state': 'scratch_replay_failed', 'error_type': type(error).__name__,
                   'company_program_executed': False, 'source_equivalence_verified': False,
                   'business_correctness_verified': False, 'benchmark_score': None}
        private=getattr(error,'receipt',receipt)
        private.update(scratch_job_cleaned=cleanup_complete,source_cpt_sha256=job['source_sha256'],dataset=job['dataset'],job_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),benchmark_score=None,benchmark_comparison_performed=False,human_approved=False)
        (output / 'failure.json').write_text(json.dumps(_json_value(private),ensure_ascii=False,indent=2),encoding='utf8')
        print(json.dumps(receipt))
        return 1
    finally:
        if admin is not None: admin.close()


if __name__ == '__main__': raise SystemExit(main())
