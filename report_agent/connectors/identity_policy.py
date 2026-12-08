"""Fail-closed effective-permission preflight; never changes enterprise grants."""
import re


class UnsafeDatabaseIdentity(ValueError):
    pass


# This is fixed application metadata SQL, not supplied by the model. No write is
# attempted to test permissions. A missing/unknown result is never approval.
PERMISSION_PROBE = """
SELECT TOP (1)
 CASE WHEN ISNULL(IS_SRVROLEMEMBER('sysadmin'),1)=1 OR EXISTS(
  SELECT 1 FROM sys.fn_my_permissions(NULL,'SERVER')
  WHERE permission_name NOT IN ('CONNECT SQL','VIEW ANY DATABASE','VIEW ANY DEFINITION','VIEW SERVER STATE','VIEW SERVER PERFORMANCE STATE','VIEW SERVER SECURITY STATE')
 ) THEN 1 ELSE 0 END AS server_unsafe,
 CASE WHEN ISNULL(IS_MEMBER('db_owner'),1)=1 OR EXISTS(
  SELECT 1 FROM sys.fn_my_permissions(NULL,'DATABASE')
  WHERE permission_name NOT IN ('CONNECT','SELECT','REFERENCES','SHOWPLAN','UNMASK')
    AND permission_name NOT LIKE 'VIEW %'
 ) THEN 1 ELSE 0 END AS database_unsafe,
 CASE WHEN EXISTS(
  SELECT 1 FROM sys.schemas s
  CROSS APPLY sys.fn_my_permissions(QUOTENAME(s.name),'SCHEMA') p
  WHERE s.name NOT IN ('sys','INFORMATION_SCHEMA')
    AND p.permission_name NOT IN ('SELECT','REFERENCES','VIEW DEFINITION')
 ) THEN 1 ELSE 0 END AS schema_unsafe,
 CASE WHEN EXISTS(
  SELECT 1 FROM sys.objects o
  CROSS APPLY sys.fn_my_permissions(QUOTENAME(OBJECT_SCHEMA_NAME(o.object_id))+'.'+QUOTENAME(o.name),'OBJECT') p
  WHERE o.is_ms_shipped=0
    AND p.permission_name NOT IN ('SELECT','REFERENCES','VIEW DEFINITION')
 ) THEN 1 ELSE 0 END AS object_unsafe
""".strip()

LEGACY_ADMIN_MEMBERSHIP_PROBE = (
    "SELECT TOP (1) IS_SRVROLEMEMBER('sysadmin') AS server_admin, "
    "IS_MEMBER('db_owner') AS database_owner"
)


def validate_identity_mode(mode):
    if mode not in {'strict_reader','application_guard_only'}:
        raise UnsafeDatabaseIdentity('Unknown database identity policy')


def reject_admin_name(user,*,mode='strict_reader'):
    validate_identity_mode(mode)
    if not isinstance(user,str) or (user.strip().casefold()=='sa' and mode=='strict_reader'):
        raise UnsafeDatabaseIdentity('Privileged sa is not permitted for report execution; provide a verified reader account')


def verify_reader_identity(cursor,*,mode='strict_reader'):
    validate_identity_mode(mode)
    try:
        cursor.execute(PERMISSION_PROBE)
    except Exception as error:
        # Compatibility-80 databases can reject the schema-qualified TVF in
        # CROSS APPLY. Never change the enterprise compatibility setting or
        # authorize an unknown reader. Only the already explicitly enabled
        # application-guard mode may recognize a positively measured sysadmin;
        # such membership proves every scope unsafe, NOT database read-only.
        args = getattr(error, 'args', ())
        if (mode != 'application_guard_only' or len(args) < 2 or args[0] != '42000'
                or not re.search(r'\(102\)', str(args[1]))):
            raise
        cursor.execute(LEGACY_ADMIN_MEMBERSHIP_PROBE)
        membership = cursor.fetchone()
        if (membership is None or len(membership) != 2 or
                any(type(v) is not int or v not in (0, 1) for v in membership) or
                membership[0] != 1):
            raise UnsafeDatabaseIdentity('Legacy identity is not a positively identified sysadmin; workload not executed') from error
        return (1, 1, 1, 1)
    row=cursor.fetchone()
    if row is None or len(row)!=4 or any(value is None or value not in (0,1) for value in row):
        raise UnsafeDatabaseIdentity('Effective permissions are writable or unverified; workload not executed')
    if mode=='strict_reader' and any(row):
        raise UnsafeDatabaseIdentity('Effective permissions are writable or unverified; workload not executed')
    return tuple(row)
