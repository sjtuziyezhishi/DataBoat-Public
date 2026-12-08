"""Fixed read-only source session/clock metadata for isolated snapshot jobs."""
from datetime import datetime, timezone
import hashlib
import re

from .preview_protocol import parse_preview_packet
from .registered_catalog import _metadata_integer


_SQL = ("SELECT TOP (1) d.name AS database_name, CONVERT(nvarchar(128),CONNECTIONPROPERTY('local_net_address')) AS endpoint, d.collation_name AS database_collation, "
        "t.collation_name AS tempdb_collation, CONVERT(nvarchar(33),GETDATE(),126) AS local_datetime, "
        "CONVERT(nvarchar(33),GETUTCDATE(),126) AS utc_datetime, "
        "@@LANGUAGE AS session_language, @@DATEFIRST AS date_first, d.compatibility_level AS compatibility_level "
        "FROM sys.databases d JOIN sys.databases t ON t.name=N'tempdb' WHERE d.name=DB_NAME()")
_FIELDS = ['database_name', 'endpoint', 'database_collation', 'tempdb_collation', 'local_datetime',
           'utc_datetime', 'session_language', 'date_first', 'compatibility_level']


def probe_source_context(transport, *, database, expected_address):
    """One closed SELECT; no caller SQL or extension to business-query grants.

    Like the module/catalog bootstrap, only fixed metadata and scalar clocks are
    accessed after the existing transport's identity/permission preflight.
    A clock sample is an observation, not a transactionally frozen business state.
    """
    if not isinstance(database, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}', database):
        raise ValueError('Explicit source database required')
    if not isinstance(expected_address, str) or not expected_address:
        raise ValueError('Independent source endpoint address required')
    identity = transport.preflight()
    if not isinstance(identity, dict) or identity.get('connected') is not True or identity.get('database') != database:
        raise ValueError('Source session database identity mismatch')
    before = datetime.now(timezone.utc).isoformat()
    packet = transport._preview(_SQL, 1)
    after = datetime.now(timezone.utc).isoformat()
    rows = parse_preview_packet(packet, 1)
    if ([column['columnName'] for column in packet['data']['columns']] != _FIELDS
            or len(rows) != 1 or rows[0]['database_name'] != database or rows[0]['endpoint'] != expected_address):
        raise ValueError('Unexpected source session metadata shape')
    row = rows[0]
    for key in ('database_collation', 'tempdb_collation'):
        if not isinstance(row[key], str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,127}', row[key]):
            raise ValueError('Invalid source collation metadata')
    for key in ('local_datetime', 'utc_datetime'):
        value = row[key]
        if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?', value):
            raise ValueError('Invalid source clock metadata')
        datetime.fromisoformat(value)
    if not isinstance(row['session_language'], str) or not row['session_language'] or len(row['session_language']) > 128:
        raise ValueError('Invalid source language metadata')
    row['date_first'] = _metadata_integer(row['date_first'], minimum=1, maximum=7)
    row['compatibility_level'] = _metadata_integer(row['compatibility_level'], minimum=80, maximum=170)
    if row['compatibility_level'] % 10:
        raise ValueError('Invalid source database compatibility level')
    return {'state': 'measured', 'identity': identity, 'context': row,
            'query_sha256': hashlib.sha256(_SQL.encode()).hexdigest(),
            'observed_before_utc': before, 'observed_after_utc': after,
            'database_modified': False, 'source_data_snapshot_consistency_verified': False,
            'verification_scope': 'source database/tempdb collation, session language/datefirst and observed wallclock only'}

_OPTIONS_SQL = ("SELECT TOP (1) DB_NAME() AS database_name, "
    "CONVERT(nvarchar(128),CONNECTIONPROPERTY('local_net_address')) AS endpoint, "
    "s.date_format AS date_format, CONVERT(int,SESSIONPROPERTY('ANSI_NULLS')) AS ansi_nulls, "
    "CONVERT(int,SESSIONPROPERTY('ANSI_PADDING')) AS ansi_padding, "
    "CONVERT(int,SESSIONPROPERTY('ANSI_WARNINGS')) AS ansi_warnings, "
    "CONVERT(int,SESSIONPROPERTY('ARITHABORT')) AS arithabort, "
    "CONVERT(int,SESSIONPROPERTY('CONCAT_NULL_YIELDS_NULL')) AS concat_null_yields_null, "
    "CONVERT(int,SESSIONPROPERTY('NUMERIC_ROUNDABORT')) AS numeric_roundabort, "
    "CONVERT(int,SESSIONPROPERTY('QUOTED_IDENTIFIER')) AS quoted_identifier, "
    "CASE WHEN (128 & @@OPTIONS)=128 THEN 1 ELSE 0 END AS arithignore "
    "FROM sys.dm_exec_sessions s WHERE s.session_id=@@SPID")
_OPTION_FIELDS = ['database_name', 'endpoint', 'date_format', 'ansi_nulls', 'ansi_padding',
                  'ansi_warnings', 'arithabort', 'concat_null_yields_null', 'numeric_roundabort',
                  'quoted_identifier', 'arithignore']


def probe_source_session_options(transport, *, database, expected_address):
    """Fixed current-session metadata only; unavailable options fail closed."""
    if not isinstance(database, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}', database):
        raise ValueError('Explicit source database required')
    if not isinstance(expected_address, str) or not expected_address:
        raise ValueError('Independent source endpoint address required')
    identity = transport.preflight()
    if not isinstance(identity, dict) or identity.get('connected') is not True or identity.get('database') != database:
        raise ValueError('Source session database identity mismatch')
    before = datetime.now(timezone.utc).isoformat()
    packet = transport._preview(_OPTIONS_SQL, 1)
    after = datetime.now(timezone.utc).isoformat()
    rows = parse_preview_packet(packet, 1)
    if ([c['columnName'] for c in packet['data']['columns']] != _OPTION_FIELDS or len(rows) != 1
            or rows[0]['database_name'] != database or rows[0]['endpoint'] != expected_address):
        raise ValueError('Unexpected source session options identity or shape')
    row = rows[0]
    if row['date_format'] not in {'mdy', 'dmy', 'ymd', 'ydm', 'myd', 'dym'}:
        raise ValueError('Unknown source date format')
    for field in _OPTION_FIELDS[3:]:
        row[field] = _metadata_integer(row[field], minimum=0, maximum=1)
    return {'state': 'measured', 'identity': identity, 'context': row,
            'query_sha256': hashlib.sha256(_OPTIONS_SQL.encode()).hexdigest(),
            'observed_before_utc': before, 'observed_after_utc': after,
            'database_modified': False, 'source_data_snapshot_consistency_verified': False,
            'verification_scope': 'current source session date format and explicit SET option observations only'}
