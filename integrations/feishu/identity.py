"""Server-side pilot mapping; callers must authenticate identities before resolution."""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json


def scalar(value, name, limit=512):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or any(ord(c) < 32 for c in value):
        raise ValueError(f'{name} must be a nonempty bounded string')
    return value


@dataclass(frozen=True)
class Identity:
    tenant_id: str
    app_id: str
    user_id: str

    def __post_init__(self):
        for name in ('tenant_id', 'app_id', 'user_id'):
            scalar(getattr(self, name), name)


@dataclass(frozen=True)
class PilotMapping:
    identity: Identity
    department_id: str
    expires_at: datetime

    def __post_init__(self):
        if not isinstance(self.identity, Identity):
            raise ValueError('trusted Identity required')
        if self.department_id not in ('pilot', 'comparison'):
            raise ValueError('only pilot/comparison are supported')
        if not isinstance(self.expires_at, datetime) or self.expires_at.utcoffset() is None:
            raise ValueError('timezone-aware pilot expiry required')


@dataclass(frozen=True)
class PilotGrant:
    subject: str
    department_id: str
    expires_at: datetime

    def validate(self):
        import re
        if not isinstance(self.subject, str) or not re.fullmatch(r'local-test:DEMO01:feishu:[0-9a-f]{64}', self.subject):
            raise PermissionError('invalid pilot subject')
        if self.department_id not in ('pilot', 'comparison'):
            raise PermissionError('invalid pilot department')
        if not isinstance(self.expires_at, datetime) or self.expires_at.utcoffset() is None or datetime.now(timezone.utc) >= self.expires_at:
            raise PermissionError('pilot authorization expired')


class IdentityResolver:
    def __init__(self, approved_mappings=()):
        self._mappings = {}
        for mapping in approved_mappings:
            if not isinstance(mapping, PilotMapping) or mapping.identity in self._mappings:
                raise ValueError('invalid or duplicate approved mapping')
            self._mappings[mapping.identity] = mapping

    def resolve(self, identity):
        if not isinstance(identity, Identity) or identity not in self._mappings:
            raise PermissionError('identity is not approved for pilot')
        mapping = self._mappings[identity]
        digest = hashlib.sha256(json.dumps([identity.tenant_id, identity.app_id, identity.user_id], ensure_ascii=True, separators=(',', ':')).encode()).hexdigest()
        grant = PilotGrant('local-test:DEMO01:feishu:' + digest, mapping.department_id, mapping.expires_at)
        grant.validate()
        return grant
