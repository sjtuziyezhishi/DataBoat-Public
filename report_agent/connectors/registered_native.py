"""Opt-in native ODBC transport behind the identical registered SELECT gate.

Profiles are administrator-owned private inputs. ApplicationIntent is advisory;
effective identity policy and AST authorization remain mandatory. This adapter
never modifies grants and never executes CPT scripts or arbitrary procedures.
"""
from dataclasses import replace

from .profiles import load_profiles, resolve_profile
from .identity_policy import reject_admin_name, verify_reader_identity
from .registered_finereport import RegisteredFineReportReadonlyTransport
from .verified_remote_routes import VerifiedRemoteRoutes
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog


class RegisteredNativeReadonlyTransport(RegisteredFineReportReadonlyTransport):
    def __init__(self, config, *, catalog, remote_routes=None, connect=None):
        if not isinstance(catalog,RegisteredNamespaceCatalog):
            raise TypeError('administrator-owned namespace catalog required')
        self.config=dict(config);self.catalog=catalog
        self.remote_routes=VerifiedRemoteRoutes(remote_routes or [],catalog)
        self.profile=replace(resolve_profile(load_profiles(config['profiles_file']),config['profile_id']),
                             database=config['database'])
        self.connection=None;self.connect=connect;self.cursor=None

    def _start(self):
        if self.connection is not None:return
        config=self.profile.connection_config()
        reject_admin_name(config.user,mode=config.identity_mode)
        connect=self.connect
        if connect is None:
            import pyodbc
            connect=pyodbc.connect
        self.connection=connect(config.connection_string(),autocommit=True,readonly=True,timeout=15)
        try:
            self.connection.timeout=30;self.cursor=self.connection.cursor()
            self.permission_flags=verify_reader_identity(self.cursor,mode=config.identity_mode)
            row=self.cursor.execute('SELECT TOP (1) DB_NAME() AS current_database').fetchone()
            if row is None or tuple(row)!=(self.profile.database,):
                raise ValueError('Native connected database does not match the configured target')
        except BaseException:
            self.close();raise

    def _preview(self, sql, limit):
        self._start()
        self.cursor.execute(sql)
        rows=self.cursor.fetchmany(limit+1)
        return {'data':{'columns':[{'columnName':c[0]} for c in self.cursor.description or []],
                        'rows':[list(row) for row in rows]}}

    def preflight(self):
        self._start()
        return {'connected':True,'database':self.profile.database,'profile_id':self.profile.id,
                'identity_mode':self.profile.identity_mode,'permission_flags':self.permission_flags,
                'database_modified':False,'database_credentials_exported':False,
                'database_readonly_enforced':False,
                'default_database_effective_permissions_readonly':not any(self.permission_flags)}

    def close(self):
        connection=self.connection;self.connection=None;self.cursor=None
        if connection is not None:connection.close()
