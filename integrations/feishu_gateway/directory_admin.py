"""Local operator tools. They never accept authorization changes over chat/MCP."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time

from authorization import Directory, DirectoryError, active, fingerprint, validate


def load(path):
    path = Directory(path).path
    raw = path.read_bytes()
    if len(raw) > 4 * 1024 * 1024:
        raise DirectoryError("directory_too_large")
    config = validate(json.loads(raw))
    if config.get("schema_version") != 2:
        raise DirectoryError("operator_tool_requires_v2")
    return config


def summary(config):
    return {"schema_version": 2, "user_id_type": "open_id",
            "mapping_version": config["mapping_version"], "admin_version": config["admin_version"],
            "policy_active": active(config, time.time()), "people": len(config["people"]),
            "admin_members": len(config["admins"]), "companies": len(config["companies"]),
            "backend_formal_identity_ready": False}


def apply(candidate, target):
    config = load(candidate)
    directory = Directory(target)
    path = directory.path
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.parent.stat().st_uid != os.getuid() or path.parent.stat().st_mode & 0o077:
        raise DirectoryError("target_requires_private_directory")
    lock_path = path.with_suffix(".lock")
    if lock_path.is_symlink():
        raise DirectoryError("unsafe_lock")
    with lock_path.open("a") as lock:
        lock_path.chmod(0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = path.read_bytes() if path.is_file() else None
        raw = (json.dumps(config, ensure_ascii=False, indent=2) + "\n").encode()
        temporary = path.with_name(path.name + "." + secrets.token_hex(6) + ".tmp")
        backup = None
        try:
            if old is not None:
                backup = path.with_name(path.stem + ".backup-" + secrets.token_hex(6) + ".json")
                with backup.open("xb") as stream:
                    backup.chmod(0o600)
                    stream.write(old)
            with temporary.open("xb") as stream:
                temporary.chmod(0o600)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(path)
            epoch = directory.audit.record(fingerprint(config), now=time.time(), schema=2)
            db = directory.audit.connect()
            try:
                with db:
                    db.execute("INSERT INTO events(at,event,previous,current,unix_uid) VALUES(?,?,?,?,?)",
                               (time.time(), "policy_applied", hashlib.sha256(old).hexdigest() if old else None,
                                hashlib.sha256(raw).hexdigest(), os.getuid()))
            finally:
                db.close()
            return {"applied": True, "authorization_epoch": epoch, "backup_created": backup is not None,
                    **summary(config)}
        except Exception:
            if old is None:
                path.unlink(missing_ok=True)
            else:
                with temporary.open("wb") as stream:
                    temporary.chmod(0o600)
                    stream.write(old)
                temporary.replace(path)
            raise
        finally:
            temporary.unlink(missing_ok=True)


def audit_summary(path, limit):
    directory = Directory(path)
    if not directory.audit.path.is_file():
        return {"events": [], "audit_exists": False}
    db = directory.audit.connect()
    db.row_factory = sqlite3.Row
    try:
        rows = db.execute("SELECT id,at,event,subject,unix_uid FROM events ORDER BY id DESC LIMIT ?",
                          (max(1, min(limit, 200)),)).fetchall()
        return {"events": [dict(row) for row in reversed(rows)], "audit_exists": True}
    finally:
        db.close()


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("validate", "apply", "audit"))
    parser.add_argument("--directory", required=True)
    parser.add_argument("--candidate")
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()
    try:
        if args.action == "validate":
            result = {"valid": True, **summary(load(args.directory))}
        elif args.action == "apply":
            if not args.candidate:
                parser.error("apply requires --candidate")
            result = apply(args.candidate, args.directory)
        else:
            result = audit_summary(args.directory, args.limit)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Exception as error:
        print(json.dumps({"valid": False, "error_code": error.code if isinstance(error, DirectoryError)
                          else "directory_operation_failed", "error_type": type(error).__name__}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
