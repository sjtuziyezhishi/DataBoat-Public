"""Authoritative local directory, explicit validity and private change audit."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time

FIELDS = ("tenant_id", "app_id", "user_id")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


class DirectoryError(PermissionError):
    def __init__(self, code):
        self.code = code
        super().__init__("请联系负责人核对组织映射、授权有效期与权限配置。")


def instant(value):
    if not isinstance(value, str):
        raise DirectoryError("invalid_validity")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError()
        return parsed.timestamp()
    except (ValueError, OverflowError):
        raise DirectoryError("invalid_validity") from None


def version(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", value):
        raise DirectoryError("invalid_version")
    return value


def principal(person):
    if not isinstance(person, dict) or person.get("user_id_type", "open_id") != "open_id":
        raise DirectoryError("unsupported_id_type")
    values = tuple(person.get(field) for field in FIELDS)
    if any(not isinstance(value, str) or not value or value != value.strip() for value in values):
        raise DirectoryError("invalid_principal")
    return values


def validate(config):
    if (not isinstance(config, dict) or type(config.get("schema_version", 1)) is not int
            or config.get("schema_version", 1) not in (1, 2)):
        raise DirectoryError("invalid_schema")
    if config.get("user_id_type", "open_id") != "open_id":
        raise DirectoryError("unsupported_id_type")
    modern = config.get("schema_version") == 2
    if modern:
        allowed = {"schema_version", "source", "user_id_type", "mapping_version", "admin_version",
                   "valid_from", "valid_until", "people", "admins", "companies", "departments"}
        if set(config) - allowed:
            raise DirectoryError("unknown_policy_fields")
        if config.get("source") != "authoritative_directory":
            raise DirectoryError("invalid_source")
        version(config.get("mapping_version"))
        version(config.get("admin_version"))
        instant(config.get("valid_until"))
    for name, expected in (("people", list), ("admins", list), ("companies", dict), ("departments", dict)):
        if not isinstance(config.get(name), expected):
            raise DirectoryError("invalid_structure")
    for collection in (config["people"], config["admins"]):
        keys = [principal(person) for person in collection]
        if len(set(keys)) != len(keys):
            raise DirectoryError("ambiguous_principal")
    for person in config["people"]:
        if modern and set(person) - {*FIELDS, "user_id_type", "display_name", "organization_id",
                                    "department_id", "pilot_department", "valid_from", "valid_until"}:
            raise DirectoryError("unknown_person_fields")
        if any(not isinstance(person.get(key), str) or not person[key] for key in ("organization_id", "department_id")):
            raise DirectoryError("ambiguous_organization")
        if person.get("pilot_department") not in (None, "pilot", "comparison"):
            raise DirectoryError("invalid_pilot_department")
    if modern and any(set(person) - {*FIELDS, "user_id_type", "display_name", "valid_from", "valid_until"}
                      for person in config["admins"]):
        raise DirectoryError("unknown_admin_fields")
    for company in config["companies"].values():
        if not isinstance(company, str) or not re.fullmatch(r"[A-Z0-9]{1,32}", company) or company == "ADMIN":
            raise DirectoryError("invalid_company")
    for departments in config["departments"].values():
        if not isinstance(departments, dict) or any(not isinstance(d, str) or not d for d in departments.values()):
            raise DirectoryError("invalid_department")
    for item in [config, *config["people"], *config["admins"]]:
        start = instant(item["valid_from"]) if "valid_from" in item else None
        end = instant(item["valid_until"]) if "valid_until" in item else None
        if start is not None and end is not None and start >= end:
            raise DirectoryError("invalid_validity")
    return config


def active(item, now):
    return (("valid_from" not in item or now >= instant(item["valid_from"]))
            and ("valid_until" not in item or now < instant(item["valid_until"])))


class Audit:
    def __init__(self, path):
        self.path = Path(path)

    def connect(self):
        if self.path.is_symlink():
            raise PermissionError()
        if not self.path.exists():
            try:
                descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(descriptor)
            except FileExistsError:
                pass
        if self.path.stat().st_uid != os.getuid():
            raise PermissionError()
        self.path.chmod(0o600)
        db = sqlite3.connect(self.path, timeout=5)
        db.executescript("""
            CREATE TABLE IF NOT EXISTS policy_seen(id INTEGER PRIMARY KEY, digest TEXT,
                epoch INTEGER NOT NULL DEFAULT 1,schema_floor INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS principals(subject TEXT PRIMARY KEY,snapshot TEXT);
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,at REAL,event TEXT,
                subject TEXT,previous TEXT,current TEXT,unix_uid INTEGER);
        """)
        return db

    def record(self, digest, subject=None, snapshot=None, now=None, schema=None):
        db = self.connect()
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                old = db.execute("SELECT digest,epoch,schema_floor FROM policy_seen WHERE id=1").fetchone()
                if schema is not None and old and schema < old[2]:
                    raise DirectoryError("schema_downgrade")
                epoch = old[1] if old else 1
                if digest is not None and (old is None or old[0] != digest):
                    epoch = old[1] + 1 if old else 1
                    db.execute("INSERT INTO events(at,event,subject,previous,current,unix_uid) VALUES(?,?,?,?,?,?)",
                               (now, "policy_loaded" if old is None else "policy_changed", None,
                                old[0] if old else None, digest, os.getuid()))
                    db.execute("INSERT OR REPLACE INTO policy_seen VALUES(1,?,?,?)",
                               (digest, epoch, max(schema or 1, old[2] if old else 1)))
                if subject is not None:
                    value = canonical(snapshot)
                    prior = db.execute("SELECT snapshot FROM principals WHERE subject=?", (subject,)).fetchone()
                    if prior is None or prior[0] != value:
                        db.execute("INSERT INTO events(at,event,subject,previous,current,unix_uid) VALUES(?,?,?,?,?,?)",
                                   (now, "principal_changed", subject, prior[0] if prior else None, value, os.getuid()))
                        db.execute("INSERT OR REPLACE INTO principals VALUES(?,?)", (subject, value))
            return epoch
        finally:
            db.close()


class Directory:
    def __init__(self, path, clock=time.time):
        self.path = Path(path).absolute()
        if (self.path.suffix.lower() != ".json" or self.path.is_symlink()
                or any(part in {"wenshu", "migration"} for part in self.path.resolve().parts)):
            raise DirectoryError("invalid_directory_path")
        self.clock = clock
        self.audit = Audit(self.path.with_suffix(".audit.sqlite"))

    def resolve(self, actor):
        key = (actor.tenant, actor.app, actor.open_id)
        # Preserve established per-user subjects. Display names never enter this key.
        subject = "feishu:" + hashlib.sha256(json.dumps(key).encode()).hexdigest()
        now, digest = self.clock(), None
        try:
            if self.path.suffix.lower() != ".json" or self.path.is_symlink():
                raise DirectoryError("invalid_directory_path")
            with self.path.open("rb") as stream:
                raw = stream.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise DirectoryError("directory_too_large")
            digest = hashlib.sha256(raw).hexdigest()
            config = validate(json.loads(raw))
            if config.get("schema_version") == 2 and self.path.stat().st_mode & 0o077:
                raise DirectoryError("directory_requires_private_permissions")
            digest = fingerprint(config)
            epoch = self.audit.record(digest, now=now, schema=config.get("schema_version", 1))
            if not active(config, now):
                raise DirectoryError("directory_expired_or_not_active")
            people = [person for person in config["people"] if principal(person) == key]
            if len(people) != 1 or not active(people[0], now):
                raise DirectoryError("person_missing_or_inactive")
            person = people[0]
            org, dept = person["organization_id"], person["department_id"]
            company = config["companies"].get(org)
            department = config["departments"].get(org, {}).get(dept)
            if not company or not department:
                raise DirectoryError("organization_unmapped")
            membership = next((p for p in config["admins"] if principal(p) == key and active(p, now)), None)
            role = "admin" if membership is not None else "employee"
            grant = {"subject": subject, "company": company, "department": department, "role": role,
                     "organization_id": org, "department_id": dept,
                     "pilot_department": person.get("pilot_department")}
            if config.get("schema_version") == 2:
                windows = [config, person] + ([membership] if membership is not None else [])
                expires = min(instant(item["valid_until"]) for item in windows if "valid_until" in item)
                grant.update(identity_source="authoritative_directory", user_id_type="open_id",
                             mapping_version=config["mapping_version"], admin_version=config["admin_version"],
                             authorization_revision=fingerprint(config), expires_at=expires,
                             authorization_epoch=epoch,
                             backend_formal_identity_ready=False,
                             backend_identity_mode="local_pilot" if role == "employee" and person.get("pilot_department")
                                 else "formal_contract_pending",
                             read_only=True, data_scope="all_configured_companies" if role == "admin" else "company_department")
            self.audit.record(digest, subject, {"allowed": True, "grant": grant}, now)
            return grant
        except (OSError, ValueError, KeyError, TypeError, PermissionError) as error:
            code = error.code if isinstance(error, DirectoryError) else "directory_unavailable_or_invalid"
            try:
                self.audit.record(digest, subject, {"allowed": False, "reason": code}, now)
            except (OSError, sqlite3.Error):
                pass
            raise DirectoryError(code) from None
        except sqlite3.Error:
            raise DirectoryError("audit_unavailable") from None

    def contract(self, actor):
        grant = self.resolve(actor)
        if grant.get("identity_source") != "authoritative_directory":
            raise DirectoryError("formal_contract_requires_v2")
        return {"identity_source": grant["identity_source"], "tenant_id": actor.tenant,
                "app_id": actor.app, "user_id_type": "open_id", "user_id": actor.open_id,
                "backend_subject": grant["subject"], "organization_id": grant["organization_id"],
                "company": grant["company"], "department_id": grant["department_id"],
                "backend_department": grant["department"], "role": grant["role"],
                "read_only": True, "data_scope": grant["data_scope"],
                "backend_formal_identity_ready": False,
                **{name: grant[name] for name in ("mapping_version", "admin_version", "authorization_revision",
                                                 "authorization_epoch", "expires_at")}}
