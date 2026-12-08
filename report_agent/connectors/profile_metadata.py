"""Closed column metadata capture using an administrator-owned native profile."""
from .identity_policy import reject_admin_name,verify_reader_identity
from .registered_catalog import probe_registered_columns


def probe_profile_columns(profile,tables,*,connect=None,max_rows=5000,timeout=15,include_storage=False):
    """No SQL input, business SELECT, grant changes or source writes.

    The existing closed metadata bootstrap validates identifiers, fields, budget
    and a shared read-only AST before the private transport executes its query.
    """
    if type(timeout) is not int or not 1<=timeout<=120:raise ValueError('Invalid metadata timeout')
    config=profile.connection_config()
    reject_admin_name(config.user,mode=config.identity_mode)
    if connect is None:
        import pyodbc
        connect=pyodbc.connect
    identities=[]
    def open_verified():
        connection=connect(config.connection_string(),autocommit=True,readonly=True,timeout=timeout)
        try:
            connection.timeout=timeout;cursor=connection.cursor()
            flags=verify_reader_identity(cursor,mode=config.identity_mode)
            cursor.execute("SELECT TOP (1) DB_NAME() AS current_database, CONVERT(nvarchar(128),CONNECTIONPROPERTY('local_net_address')) AS endpoint")
            row=cursor.fetchone()
            if row is None or len(row)!=2 or row[0]!=profile.database or not isinstance(row[1],str) or not row[1]:
                raise ValueError('Native metadata database/endpoint identity mismatch')
            identity={'connected':True,'database':row[0],'endpoint':row[1],
                      'profile_id':profile.id,'identity_mode':config.identity_mode,'permission_flags':flags}
            if identities and identity!=identities[0]:raise ValueError('Native metadata identity changed during capture')
            identities.append(identity)
            return connection,cursor,identity
        except Exception:
            connection.close();raise
    class FixedColumnTransport:
        def preflight(self):
            connection,cursor,identity=open_verified()
            connection.close();return identity
        def _preview(self,sql,limit):
            connection,cursor,identity=open_verified()
            try:
                cursor.execute(sql);rows=cursor.fetchmany(limit+1)
                return {'data':{'columns':[{'columnName':item[0]} for item in cursor.description or ()],
                                'rows':[list(row) for row in rows]}}
            finally:connection.close()
    return probe_registered_columns(FixedColumnTransport(),profile.database,tables,[profile.database],max_rows=max_rows,include_storage=include_storage)
