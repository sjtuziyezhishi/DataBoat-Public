"""Owned exports produced only from complete, trusted Bridge table snapshots."""
import csv
import hashlib
import io
import json
import os
import uuid
from contextlib import contextmanager
from pathlib import Path


class Attachments:
    def __init__(self, gateway):
        self.gateway = gateway
        database = Path(gateway.path)
        self.folder = database.parent / (database.stem + "_files")
        with gateway.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS attachments(
                    id TEXT PRIMARY KEY, job TEXT NOT NULL, source TEXT NOT NULL,
                    request_id TEXT NOT NULL, format TEXT NOT NULL, name TEXT NOT NULL,
                    total_rows INTEGER NOT NULL, sha256 TEXT NOT NULL,
                    UNIQUE(job,source,format));
                CREATE TABLE IF NOT EXISTS attachment_deliveries(
                    file_id TEXT PRIMARY KEY, outbox_id TEXT NOT NULL UNIQUE);
                CREATE TABLE IF NOT EXISTS file_uploads(
                    attachment_id TEXT NOT NULL, app_id TEXT NOT NULL, file_key TEXT NOT NULL,
                    PRIMARY KEY(attachment_id,app_id));
            """)

    def export_table(self, job_id, snapshot):
        if snapshot.get("complete") is not True:
            raise ValueError("预览不能导出为完整附件")
        columns, rows = snapshot["columns"], snapshot["rows"]
        count = snapshot["total_rows"]
        if (not isinstance(columns, list) or not all(isinstance(c, str) for c in columns)
                or not isinstance(rows, list) or not isinstance(count, int)
                or count != len(rows) or any(not isinstance(r, list) or len(r) != len(columns) for r in rows)):
            raise ValueError("完整结果的列或行数不一致")
        source = snapshot["table_id"]
        if not isinstance(source, str) or not source:
            raise ValueError("缺少结果来源标识")
        with self.gateway.db() as db:
            job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if (job is None or not self.gateway.authorized(job)
                or job["request_id"] != snapshot["request_id"]):
            raise PermissionError("结果不属于当前任务")
        # JSONL is lossless for NULL versus empty string. CSV follows the backend
        # convention: NULL is blank. Both exports contain every original row.
        jsonl = json.dumps({"columns": columns, "total_rows": count}, ensure_ascii=False) + "\n"
        jsonl += "".join(json.dumps(r, ensure_ascii=False, allow_nan=False) + "\n" for r in rows)
        csv_stream = io.StringIO(newline="")
        writer = csv.writer(csv_stream)
        writer.writerow(columns)
        writer.writerows(rows)
        content = {"csv": csv_stream.getvalue().encode("utf-8-sig"), "jsonl": jsonl.encode()}
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        exported = []
        for format_name, raw in content.items():
            digest = hashlib.sha256(raw).hexdigest()
            with self.gateway.db() as db:
                existing = db.execute("SELECT * FROM attachments WHERE job=? AND source=? AND format=?",
                                      (job_id, source, format_name)).fetchone()
                if existing:
                    if existing["sha256"] != digest:
                        raise ValueError("同一来源的结果文件已发生变化")
                    exported.append(self.public(existing))
                    continue
            identity = uuid.uuid4().hex
            path = self.folder / identity
            # A private unique file is only registered once its bytes are complete.
            with path.open("xb") as stream:
                os.chmod(path, 0o600)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            name = ("Mock-" if snapshot.get("mock") else "") + "结果-" + identity[:8] + "." + format_name
            try:
                with self.gateway.db() as db:
                    db.execute("INSERT INTO attachments VALUES(?,?,?,?,?,?,?,?)",
                               (identity, job_id, source, snapshot["request_id"], format_name, name, count, digest))
                    row = db.execute("SELECT * FROM attachments WHERE id=?", (identity,)).fetchone()
            except Exception:
                path.unlink(missing_ok=True)
                raise
            exported.append(self.public(row))
        return exported

    @staticmethod
    def public(row):
        value = {"file_id": row["id"], "request_id": row["request_id"] or None, "name": row["name"],
                "format": row["format"], "total_rows": row["total_rows"],
                "sha256": row["sha256"], "complete": True}
        if row["format"] == "md":
            value.update(content_kind="answer_text", total_rows=None)
        return value

    def export_text(self, job_id, text):
        raw = text.encode("utf-8")
        digest = hashlib.sha256(raw).hexdigest()
        source = "answer:" + digest
        with self.gateway.db() as db:
            job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if job is None or not self.gateway.authorized(job):
                raise PermissionError("Answer not owned")
            existing = db.execute("SELECT * FROM attachments WHERE job=? AND source=? AND format='md'",
                                  (job_id, source)).fetchone()
        if existing:
            return self.public(existing)
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        identity = uuid.uuid4().hex
        path = self.folder / identity
        with path.open("xb") as stream:
            os.chmod(path, 0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            with self.gateway.db() as db:
                db.execute("INSERT INTO attachments VALUES(?,?,?,?,?,?,?,?)",
                           (identity, job_id, source, job["request_id"] or "", "md",
                            "原始回答-" + identity[:8] + ".md", 0, digest))
                return self.public(db.execute("SELECT * FROM attachments WHERE id=?", (identity,)).fetchone())
        except Exception:
            path.unlink(missing_ok=True)
            raise

    def owned(self, identity, job_id):
        if (not isinstance(identity, str) or len(identity) != 32
                or any(c not in "0123456789abcdef" for c in identity)):
            raise PermissionError("文件编号无效")
        with self.gateway.db() as db:
            row = db.execute("SELECT * FROM attachments WHERE id=? AND job=?", (identity, job_id)).fetchone()
            job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None or job is None or not self.gateway.authorized(job):
            raise PermissionError("文件不属于当前任务或授权")
        return row

    @contextmanager
    def open(self, identity, job_id):
        row = self.owned(identity, job_id)
        descriptor = os.open(self.folder / identity, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "rb") as stream:
            digest = hashlib.sha256()
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
            if digest.hexdigest() != row["sha256"]:
                raise ValueError("结果文件完整性检查失败")
            stream.seek(0)
            yield stream

    def upload_key(self, identity, job_id, app_id):
        self.owned(identity, job_id)
        with self.gateway.db() as db:
            row = db.execute("SELECT file_key FROM file_uploads WHERE attachment_id=? AND app_id=?",
                             (identity, app_id)).fetchone()
        return row["file_key"] if row else None

    def remember_upload(self, identity, job_id, app_id, file_key):
        self.owned(identity, job_id)
        with self.gateway.db() as db:
            db.execute("INSERT OR REPLACE INTO file_uploads VALUES(?,?,?)", (identity, app_id, file_key))
