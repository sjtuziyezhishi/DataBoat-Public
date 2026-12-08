"""Private, stable database profiles shared by main and optional integrations."""
from dataclasses import dataclass
import ipaddress,json,os,re,sys
from pathlib import Path
from .sqlserver_readonly import SQLServerReadonlyConfig
from .identity_policy import validate_identity_mode,verify_reader_identity,reject_admin_name


@dataclass(frozen=True)
class DatabaseProfile:
    id: str
    alias: str
    host: str
    port: int
    database: str
    credential_file: Path
    identity_mode: str='strict_reader'
    trust_server_certificate: bool=False

    def connection_config(self,*,driver='ODBC Driver 18 for SQL Server'):
        path=self.credential_file
        if path.is_symlink() or not path.is_file():raise ValueError('Missing regular private credential file')
        if sys.platform!='win32' and path.stat().st_mode & 0o077:raise ValueError('Credential file must be private mode 0600')
        data=json.loads(path.read_text(encoding='utf8'))
        return SQLServerReadonlyConfig.from_env({
            'U9_REVIEW_HOST':self.host+','+str(self.port),'U9_REVIEW_DATABASE':self.database,
            'U9_REVIEW_USER':data['user'],'U9_REVIEW_PASSWORD':data['password'],
            'U9_REVIEW_DRIVER':driver,'U9_REVIEW_IDENTITY_MODE':self.identity_mode,
            'U9_REVIEW_TRUST_SERVER_CERTIFICATE':str(self.trust_server_certificate).lower(),
        })


def load_profiles(path):
    path=Path(path).resolve();data=json.loads(path.read_text(encoding='utf8'))
    if data.get('application_guard_required') is not True or not isinstance(data.get('profiles'),list):
        raise ValueError('Explicit application read-only guard is required')
    result=[]
    for row in data['profiles']:
        if any(key in row for key in ['password','user','connection_string','token']):raise ValueError('Inline secrets are forbidden')
        if not isinstance(row.get('id'),str) or not re.fullmatch('[a-z0-9][a-z0-9_-]{0,79}',row['id']):raise ValueError('Invalid stable profile ID')
        if not ipaddress.ip_address(row['host']).is_loopback:raise ValueError('Profiles must use loopback relay listeners')
        if type(row['port']) is not int or not 1<=row['port']<=65535:raise ValueError('Invalid profile port')
        if any(not isinstance(row.get(key),str) or not row[key].strip() or any(c in row[key] for c in ';\0\r\n') for key in ['alias','database']):raise ValueError('Invalid profile alias/database')
        credential=Path(row['credential_file'])
        if not credential.is_absolute():raise ValueError('Credential path must be private and absolute')
        mode=row.get('identity_mode','strict_reader');validate_identity_mode(mode)
        trust=row.get('trust_server_certificate',False)
        if type(trust) is not bool:raise ValueError('Invalid certificate trust policy')
        result.append(DatabaseProfile(row['id'],row['alias'],row['host'],row['port'],row['database'],credential,mode,trust))
    if len({p.id for p in result})!=len(result):raise ValueError('Duplicate profile IDs')
    return tuple(result)


def resolve_profile(profiles,selector):
    exact=[p for p in profiles if p.id==selector]
    matches=exact or [p for p in profiles if p.alias==selector]
    if len(matches)!=1:raise ValueError('Unknown or ambiguous profile; use the stable ID')
    return matches[0]


def verify_profile(profile,*,connect=None,driver='ODBC Driver 18 for SQL Server',timeout=10):
    """Fixed metadata only. Does not submit arbitrary SQL or modify privileges."""
    config=profile.connection_config(driver=driver);reject_admin_name(config.user,mode=config.identity_mode)
    if connect is None:
        import pyodbc
        connect=pyodbc.connect
    connection=connect(config.connection_string(),autocommit=True,readonly=True,timeout=timeout)
    try:
        connection.timeout=timeout;cursor=connection.cursor()
        flags=verify_reader_identity(cursor,mode=config.identity_mode)
        cursor.execute('SELECT TOP (1) DB_NAME() AS current_database')
        actual=cursor.fetchone()
        if not actual or actual[0]!=profile.database:raise ValueError('Connected database does not match the registered profile')
        return {'profile_id':profile.id,'alias':profile.alias,'database':profile.database,'connected':True,
                'identity_mode':profile.identity_mode,'permission_flags':flags,
                'database_readonly_enforced':False,'database_modified':False}
    finally:connection.close()
