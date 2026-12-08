"""Run a pinned original batch on an existing independent restricted engine.

This is the native execution increment, not a score-certification CLI. It reuses
the diagnostic CLI's pinned input preflight and secret-safe local connector. No
company connection or service lifecycle operation is performed here.
"""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import sys
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.replay_scratch_program import preflight, _read, _path, _json_value
from report_agent.evaluation.scratch_control_runtime import _context, _session_options
from report_agent.evaluation.scratch_jobs import scratch_job
from report_agent.evaluation.native_batch_compile import compile_native_bound_batch
from report_agent.evaluation.native_batch_execute import execute_native_bound_batch


def configure_native_session(connection, context_raw, context_sha, options_raw, options_sha):
    """Apply captured semantic SET options, then observe the actual session."""
    packet, context, _ = _context(context_raw, context_sha)
    options = _session_options(options_raw, options_sha, packet)
    if options is None:
        raise ValueError('Measured source SET options are required for native replay')
    compatibility=context.get('compatibility_level')
    if type(compatibility) is not int or compatibility not in range(80,171,10):
        raise ValueError('Measured source compatibility level required for native replay')
    cursor = connection.cursor()
    collation = cursor.execute("SELECT CONVERT(nvarchar(128),DATABASEPROPERTYEX(DB_NAME(),'Collation'))").fetchone()
    if collation is None or tuple(collation) != (context['database_collation'],):
        raise ValueError('Actual scratch database collation differs')
    actual_compatibility=cursor.execute('SELECT compatibility_level FROM sys.databases WHERE name=DB_NAME()').fetchone()
    if actual_compatibility is None or tuple(actual_compatibility)!=(compatibility,):
        raise ValueError('Actual scratch database compatibility level differs')
    language = context['session_language'].replace("'", "''")
    cursor.execute("SET LANGUAGE N'" + language + "'; SET DATEFIRST " + str(context['date_first']) + '; SET NOCOUNT ON')
    cursor.execute('SET DATEFORMAT ' + options['date_format'])
    keys = ('ansi_nulls', 'ansi_padding', 'ansi_warnings', 'arithabort',
            'concat_null_yields_null', 'numeric_roundabort', 'quoted_identifier', 'arithignore')
    for key in keys:
        if key not in options:
            raise ValueError('Complete measured source SET options required')
        cursor.execute('SET ' + key.upper() + (' ON' if options[key] else ' OFF'))
    sql = ("SELECT @@LANGUAGE, @@DATEFIRST, s.date_format, "
        + ','.join("CONVERT(int,SESSIONPROPERTY('" + key.upper() + "'))" for key in keys[:-1])
        + ", CASE WHEN (128 & @@OPTIONS)=128 THEN 1 ELSE 0 END, "
        "CONVERT(nvarchar(33),GETDATE(),126),CONVERT(nvarchar(33),GETUTCDATE(),126) "
        "FROM sys.dm_exec_sessions s WHERE s.session_id=@@SPID")
    before = datetime.now(timezone.utc).isoformat()
    row = cursor.execute(sql).fetchone()
    after = datetime.now(timezone.utc).isoformat()
    expected = (context['session_language'], context['date_first'], options['date_format'], *(options[k] for k in keys))
    if row is None or tuple(row[:len(expected)]) != expected:
        raise ValueError('Applied native session options did not verify')
    return {'semantic_context': {'database_collation': context['database_collation'],'compatibility_level':compatibility,
        'session_language': row[0], 'date_first': row[1],
        'options': {**{k: options[k] for k in keys}, 'date_format': row[2]}},
        'local_datetime': row[-2], 'utc_datetime': row[-1],
        'observed_before_utc': before, 'observed_after_utc': after,
        'clock_policy': 'actual_native_live_clock_no_substitution',
        'query_sha256': hashlib.sha256(sql.encode()).hexdigest()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job', type=Path, required=True)
    parser.add_argument('--live', action='store_true')
    args = parser.parse_args(argv)
    path = args.job.resolve(); job = json.loads(path.read_text(encoding='utf-8-sig'))
    query, snapshots, context_raw, context, _ = preflight(job, path.parent)
    captures_raw = _read(_path(path.parent, job['native_captures_file']), job['native_captures_sha256'])
    captures = json.loads(captures_raw)
    plan = compile_native_bound_batch(query, parameters=job['parameters'],
        input_tables=[s['table'] for s in snapshots], object_bindings=job['object_bindings'], captures=captures,clock_context=job.get('clock_context'))
    if not args.live:
        print(json.dumps({'state': 'native_offline_preflight_passed', 'program_sha256': plan['sql_sha256'],
            'comparison_authorized': False, 'company_program_executed': False}))
        return 0
    output = _path(path.parent, job['output']); output.mkdir(mode=0o700, parents=True, exist_ok=False)
    admin = None; cleaned = False; result = None; deferred = None; phase='local_connection'
    started = datetime.now(timezone.utc).isoformat()
    try:
        import pyodbc
        instance = job['scratch_instance']; credentials_path = _path(path.parent, instance['admin_credentials_file'])
        if credentials_path.is_symlink() or not credentials_path.is_file():
            raise ValueError('Private local scratch credential file required')
        if os.name != 'nt' and credentials_path.stat().st_mode & 0o077:
            raise ValueError('Local scratch credential file must be mode0600')
        credentials = json.loads(credentials_path.read_text())
        if credentials.get('user', 'sa') != 'sa' or not isinstance(credentials.get('password'), str) or not credentials['password']:
            raise ValueError('Existing isolated scratch administrator credential required')
        def connect(login, password, database, autocommit):
            return pyodbc.connect('DRIVER={ODBC Driver 18 for SQL Server};SERVER=127.0.0.1,' + str(instance['port'])
                + ';DATABASE={' + database.replace('}', '}}') + '};UID={' + login.replace('}', '}}')
                + '};PWD={' + password.replace('}', '}}') + '};Encrypt=yes;TrustServerCertificate=yes;',
                autocommit=autocommit, timeout=15)
        admin = connect('sa', credentials['password'], 'master', True)
        with scratch_job(admin, lambda database, user, password: connect(user, password, database, False),
                snapshots=snapshots, port=instance['port'], database_collation=context['database_collation'],
                database_compatibility_level=context.get('compatibility_level')) as work:
            try:
                phase='native_session_configuration'
                session = configure_native_session(work['connection'], context_raw, job['source_context_sha256'],
                    _read(_path(path.parent, job['source_options_file']), job['source_options_sha256']), job['source_options_sha256'])
                phase='native_batch_execution'
                result = execute_native_bound_batch(work['connection'], query, parameters=job['parameters'],
                    input_tables=work['input_tables'], object_bindings=job['object_bindings'], captures=captures,
                    database=work['database'], user=work['user'], port=work['port'],
                    max_rows=job.get('max_rows', 2000), timeout=job.get('timeout_seconds', 120),clock_context=job.get('clock_context'))
                session_after = configure_native_session(work['connection'], context_raw, job['source_context_sha256'],
                    _read(_path(path.parent, job['source_options_file']), job['source_options_sha256']), job['source_options_sha256'])
                result.update(native_session_before=session, native_session_after=session_after)
            except Exception as error:
                deferred = error
        cleaned = True
        if deferred is not None:
            raise deferred
        result.update(state='native_bound_batch_executed', outputs=[{k: result[k] for k in
            ('columns','rows','native_column_metadata','exact_row_count','complete','truncated')}],
            scratch_job_cleaned=True, source_cpt_sha256=job['source_sha256'], dataset=job['dataset'],
            job_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), source_context_sha256=job['source_context_sha256'],
            source_options_sha256=job['source_options_sha256'], native_captures_sha256=job['native_captures_sha256'],
            company_program_executed=False, started_at_utc=started, finished_at_utc=datetime.now(timezone.utc).isoformat(),
            source_data_snapshot_consistency_verified=False, historical_finereport_session_equivalence_verified=False,
            benchmark_score=None, human_approved=False)
        (output/'result.json').write_text(json.dumps(_json_value(result), ensure_ascii=False, indent=2), encoding='utf8')
        print(json.dumps({'state': result['state'], 'scratch_job_cleaned': True, 'comparison_authorized': False}))
        return 0
    except Exception as error:
        receipt = {'state':'native_bound_batch_failed','error_type':type(error).__name__,
            'scratch_job_cleaned':cleaned,'company_program_executed':False,'comparison_authorized':False,
            'job_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'source_cpt_sha256':job['source_sha256'],
            'dataset':job['dataset'],'started_at_utc':started,'finished_at_utc':datetime.now(timezone.utc).isoformat(),
            'failure_phase':phase}
        if phase=='native_batch_execution':
            receipt['native_error_numbers']=sorted({int(v) for v in re.findall(r'\(([0-9]{3,6})\)',str(error))})
        if isinstance(error,ValueError) and phase!='local_connection':
            receipt['validation_reason']=str(error)
        (output/'failure.json').write_text(json.dumps(receipt, indent=2), encoding='utf8')
        print(json.dumps(receipt)); return 1
    finally:
        if admin is not None:
            admin.close()


if __name__ == '__main__':
    raise SystemExit(main())
