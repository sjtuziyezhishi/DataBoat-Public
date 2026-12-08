"""Execute a compiler-bound batch on a caller-owned restricted scratch job.

No company profiles are read and no database is provisioned here. The caller
must use scratch_jobs.scratch_job on an independently verified local engine,
and retains transaction rollback, connection closure and owned-job cleanup.
Native execution is evidence only: reference certification and comparison
authorization require the separate evaluator consistency/context contract.
"""
import re

from .native_batch_compile import compile_native_bound_batch


def execute_native_bound_batch(connection, source, *, parameters, input_tables,
        object_bindings, captures, database, user, port, max_rows, timeout, clock_context=None):
    """Compile internally, verify physical identity, return one complete rowset.

    Row-count-only ODBC packets are consumed through the end of the batch, so
    later native guard errors cannot be hidden by an earlier output SELECT.
    This does not certify source session equivalence or input stability, and
    does not change or synthesize source GETDATE/session semantics.
    """
    if (not isinstance(database, str) or not re.fullmatch(r'evoq_job_[a-f0-9]{6,32}', database)
            or not isinstance(user, str) or not re.fullmatch(r'job_[a-f0-9]{6,32}', user)
            or type(port) is not int or not 1024 <= port <= 65535):
        raise ValueError('Explicit scratch job database/user/port required')
    if (type(max_rows) is not int or not 1 <= max_rows <= 5000
            or type(timeout) is not int or not 1 <= timeout <= 120):
        raise ValueError('Finite result and timeout budget required')
    if connection.autocommit is not False:
        raise ValueError('Caller-owned rollback transaction required')
    plan = compile_native_bound_batch(source, parameters=parameters,
        input_tables=input_tables, object_bindings=object_bindings, captures=captures,clock_context=clock_context)
    connection.timeout = timeout
    cursor = connection.cursor()
    identity = cursor.execute("SELECT DB_NAME(), CONVERT(nvarchar(128),CONNECTIONPROPERTY('local_net_address')), "
        "CONVERT(int,CONNECTIONPROPERTY('local_tcp_port')), IS_SRVROLEMEMBER('sysadmin'), IS_MEMBER('db_owner'), USER_NAME()").fetchone()
    if identity is None or tuple(identity) != (database, '127.0.0.1', port, 0, 0, user):
        raise ValueError('Restricted local scratch identity mismatch')
    cursor.execute(plan['sql'])
    result = None
    while True:
        if cursor.description is not None:
            if result is not None:
                raise ValueError('Unexpected extra native batch output')
            description = cursor.description
            names = [column[0] for column in description]
            if (not names or any(not isinstance(n, str) or not n for n in names)
                    or len({n.casefold() for n in names}) != len(names)):
                raise ValueError('Unique explicit result names required')
            rows = list(cursor.fetchmany(max_rows + 1))
            if len(rows) > max_rows:
                raise ValueError('Native result row budget exceeded; no truncated scoring')
            if any(len(row) != len(names) for row in rows):
                raise ValueError('Invalid native result row width')
            metadata = [{'name': c[0],
                'python_type': getattr(c[1], '__module__', '') + '.' + getattr(c[1], '__name__', str(c[1])),
                'display_size': c[2], 'internal_size': c[3], 'precision': c[4],
                'scale': c[5], 'null_ok': c[6]} for c in description]
            result = {'columns': names, 'rows': rows, 'native_column_metadata': metadata,
                'exact_row_count': len(rows), 'complete': True, 'truncated': False}
        if not cursor.nextset():
            break
    if result is None:
        raise ValueError('Native batch did not return a concrete output')
    return {**result,
        'source_sha256': plan['source_sha256'], 'bound_source_sha256': plan['bound_source_sha256'],
        'program_sha256': plan['sql_sha256'], 'parameters_sha256': plan['parameters_sha256'],
        'bindings_sha256': plan['bindings_sha256'], 'captures_sha256': plan['captures_sha256'],
        'clock_context':plan['clock_context'],'clock_context_sha256':plan['clock_context_sha256'],
        'guards': plan['guards'], 'native_batch_executed': True,
        'comparison_authorized': False, 'source_equivalence_verified': False,
        'business_correctness_verified': False, 'transaction_committed_by_runner': False}
