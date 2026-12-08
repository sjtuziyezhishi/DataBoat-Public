"""Owner-approved principals. Organization metadata never grants an admin role."""
import hashlib
import json
import time
from pathlib import Path

from authorization import Audit, canonical, fingerprint, instant
from backend_connection_api import private_json
from gateway import Actor
from result_status import FormalIdentityRequired


def subject_for(actor):
    return 'feishu:' + hashlib.sha256(canonical(vars(actor)).encode()).hexdigest()


class MultiDirectory:
    def __init__(self, path):
        self.path = Path(path).absolute()
        self.audit = Audit(self.path.with_suffix('.audit.sqlite'))

    def entries(self):
        policy = private_json(self.path)
        if (set(policy) != {'schema_version', 'version', 'valid_until', 'members'}
                or policy['schema_version'] != 1 or not isinstance(policy['version'], str)
                or not policy['version'] or not isinstance(policy['members'], list)
                or time.time() >= instant(policy['valid_until'])):
            raise PermissionError('invalid_or_expired_directory')
        seen = set()
        for item in policy['members']:
            if (set(item) != {'actor', 'role', 'company', 'department_id', 'backend_department', 'enabled'}
                    or set(item['actor']) != {'tenant', 'app', 'open_id'}
                    or not all(isinstance(v, str) and v and v == v.strip() for v in item['actor'].values())
                    or item['role'] not in ('admin', 'employee') or type(item['enabled']) is not bool):
                raise ValueError('invalid_member')
            for name in ('company', 'department_id', 'backend_department'):
                if item[name] is not None and (not isinstance(item[name], str) or not item[name]):
                    raise ValueError('invalid_organization')
            if item['role'] == 'employee' and not all(item[k] for k in ('company', 'department_id', 'backend_department')):
                raise ValueError('employee_organization_required')
            key = canonical(item['actor'])
            if key in seen:
                raise ValueError('duplicate_actor')
            seen.add(key)
        return policy

    def resolve(self, actor):
        policy = self.entries()
        digest = fingerprint(policy)
        epoch = self.audit.record(digest, now=time.time(), schema=1)
        matches = [m for m in policy['members'] if m['actor'] == vars(actor) and m['enabled']]
        if len(matches) != 1:
            raise PermissionError('actor_not_authorized')
        member = matches[0]
        grant = {'subject': subject_for(actor), 'role': member['role'], 'company': member['company'],
                 'department': member['backend_department'], 'department_id': member['department_id'],
                 'pilot_department': None, 'read_only': True,
                 'identity_source': 'owner_approved_multi_directory',
                 'data_scope': 'all_configured_companies' if member['role'] == 'admin' else 'company_department',
                 'authorization_revision': digest, 'authorization_epoch': epoch,
                 'expires_at': instant(policy['valid_until'])}
        self.audit.record(digest, grant['subject'], grant, time.time())
        return grant


def validate_backend_identity(actual, expected):
    """No subject rewrite, ADMIN fallback, or acceptance of company-only employees."""
    if not isinstance(actual, dict) or actual.get('subject') != expected['subject']:
        raise FormalIdentityRequired('backend_subject_not_independent')
    if actual.get('role') != expected['role']:
        raise FormalIdentityRequired('backend_role_mismatch')
    if actual.get('expires_at') is not None and instant(actual['expires_at']) <= time.time():
        raise PermissionError('backend_identity_expired')
    if actual.get('read_only') is False:
        raise PermissionError('backend_identity_not_readonly')
    if expected['role'] == 'admin':
        if actual.get('data_scope') not in ('all_data', 'all_configured_companies'):
            raise FormalIdentityRequired('backend_admin_scope_unavailable')
    elif (actual.get('org_code') != expected['company']
          or actual.get('department_id') != expected['department']
          or actual.get('data_scope') != 'company_department'):
        raise FormalIdentityRequired('backend_department_scope_unavailable')
    return actual
