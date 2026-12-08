"""Disposable job provisioning on the dedicated local evaluator SQL Server.

No company connection profiles are read. The trusted caller supplies a pinned
local administrator connection and a private job-connection factory. Passwords
exist only while provisioning/connecting and never enter returned metadata.
"""
from contextlib import contextmanager
import secrets
import re
from .scratch_snapshots import compile_snapshot,load_snapshot,identifier


def _prepare_snapshots(plans):
    if not isinstance(plans,list) or not 1<=len(plans)<=50:raise ValueError('One to fifty complete snapshots required')
    prepared=[];names=set();total_bytes=0;total_rows=0
    for plan in plans:
        try:
            checked=compile_snapshot(plan['raw'],expected_sha256=plan['source_sha256'],source_id=plan['source_id'],
                context=plan['context'],table=plan['table'],max_rows=plan['max_rows'])
        except (KeyError,TypeError) as error:raise ValueError('Invalid trusted snapshot plan') from error
        name=checked['table'].casefold()
        if name in names:raise ValueError('Duplicate input snapshot table')
        names.add(name);total_bytes+=len(checked['raw']);total_rows+=len(checked['rows'])
        if total_bytes>64*1024*1024 or total_rows>100000:raise ValueError('Combined snapshot budget exceeded')
        prepared.append(checked)
    return prepared


@contextmanager
def scratch_job(admin_connection,connect_job,*,snapshots,port,database_collation=None,database_compatibility_level=None):
    """Yield a restricted connection, then rollback/close/drop owned objects.

    The administrator connection must already point at the dedicated scratch
    server (not an arbitrary local SQL installation). The caller retains it.
    `connect_job(database, user, password)` must connect directly to that same
    pinned local instance, with autocommit disabled. No password is returned.
    """
    plans=_prepare_snapshots(snapshots)
    if database_collation is not None and (not isinstance(database_collation,str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,127}',database_collation)):
        raise ValueError('Explicit safe source database collation required')
    if database_compatibility_level is not None and (type(database_compatibility_level) is not int
            or database_compatibility_level not in range(80,171,10)):
        raise ValueError('Explicit supported source database compatibility level required')
    if type(port) is not int or not 1024<=port<=65535 or not callable(connect_job):
        raise ValueError('Explicit local port and job connection factory required')
    if admin_connection.autocommit is not True:raise ValueError('Scratch provisioning requires isolated autocommit admin')
    admin_connection.timeout=15;cursor=admin_connection.cursor()
    identity=cursor.execute("SELECT DB_NAME(), CONVERT(nvarchar(128),CONNECTIONPROPERTY('local_net_address')), "
        "CONVERT(int,CONNECTIONPROPERTY('local_tcp_port')), IS_SRVROLEMEMBER('sysadmin')").fetchone()
    if identity is None or tuple(identity)!=('master','127.0.0.1',port,1):
        raise ValueError('Dedicated local scratch administrator identity mismatch')
    suffix=secrets.token_hex(12);database='evoq_job_'+suffix;user='job_'+suffix
    db=identifier(database);login=identifier(user);password='Evoq!'+secrets.token_hex(24)
    database_created=login_created=False;connection=None
    try:
        cursor.execute('CREATE DATABASE '+db+(' COLLATE '+database_collation if database_collation else ''));database_created=True
        if database_compatibility_level is not None:
            cursor.execute('ALTER DATABASE '+db+' SET COMPATIBILITY_LEVEL = '+str(database_compatibility_level))
        # Only a generated hex-based password is interpolated into this local DDL.
        cursor.execute("CREATE LOGIN "+login+" WITH PASSWORD='"+password+"', CHECK_POLICY=ON");login_created=True
        cursor.execute('DENY VIEW ANY DATABASE TO '+login)
        cursor.execute('USE '+db)
        cursor.execute('CREATE USER '+login+' FOR LOGIN '+login)
        cursor.execute('CREATE SCHEMA inputs AUTHORIZATION dbo')
        cursor.execute('CREATE SCHEMA work AUTHORIZATION '+login)
        loaded=[load_snapshot(cursor,plan,database=database,port=port) for plan in plans]
        cursor.execute('GRANT SELECT ON SCHEMA::inputs TO '+login)
        cursor.execute('GRANT CREATE TABLE TO '+login)
        cursor.execute('GRANT ALTER ON SCHEMA::work TO '+login)
        connection=connect_job(database,user,password)
        if connection.autocommit is not False:raise ValueError('Restricted job connection must support rollback')
        connection.timeout=15
        job_identity=connection.cursor().execute("SELECT DB_NAME(), CONVERT(nvarchar(128),CONNECTIONPROPERTY('local_net_address')), "
            "CONVERT(int,CONNECTIONPROPERTY('local_tcp_port')), IS_SRVROLEMEMBER('sysadmin'), IS_MEMBER('db_owner'), USER_NAME()").fetchone()
        if job_identity is None or tuple(job_identity)!=(database,'127.0.0.1',port,0,0,user):
            raise ValueError('Restricted job connection identity mismatch')
        yield {'database':database,'user':user,'port':port,'connection':connection,
               'input_tables':[p['table'] for p in plans],'snapshots':loaded,'business_correctness_verified':False}
    finally:
        password=None;errors=[]
        if connection is not None:
            for action in (connection.rollback,connection.close):
                try:action()
                except Exception as error:errors.append(error)
        if database_created:
            try:
                cursor.execute('USE master');cursor.execute('DROP DATABASE '+db)
            except Exception as error:errors.append(error)
        if login_created:
            try:cursor.execute('DROP LOGIN '+login)
            except Exception as error:errors.append(error)
        if errors:raise RuntimeError('Scratch cleanup incomplete; preserve private job diagnostics') from errors[0]
