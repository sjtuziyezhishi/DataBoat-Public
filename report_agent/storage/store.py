"""SQLite-backed persistence with append-only audit history."""

import json
import sqlite3
from pathlib import Path
from typing import Any, Mapping, Protocol

from report_agent.domain.artifacts import HumanDecision
from report_agent.domain.validation import require_non_negative, require_text

from .schema import SCHEMA_SQL


class SerializableArtifact(Protocol):
    report_id: str
    version: int

    def to_dict(self) -> dict[str, Any]: ...


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.connection = sqlite3.connect(str(self.path))
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript(SCHEMA_SQL)
        self.connection.commit()

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def table_names(self) -> set[str]:
        rows = self.connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
        return {str(row["name"]) for row in rows}

    def _ensure_report(self, report_id: str) -> None:
        require_text(report_id, "report_id")
        self.connection.execute(
            "INSERT OR IGNORE INTO report_skus(report_id) VALUES (?)", (report_id,)
        )

    def save_artifact(self, artifact_type: str, artifact: SerializableArtifact) -> None:
        require_text(artifact_type, "artifact_type")
        self._ensure_report(artifact.report_id)
        payload = json.dumps(artifact.to_dict(), ensure_ascii=False, sort_keys=True)
        self.connection.execute(
            """INSERT INTO artifacts(report_id, artifact_type, version, payload_json)
               VALUES (?, ?, ?, ?)""",
            (artifact.report_id, artifact_type, artifact.version, payload),
        )
        self.connection.commit()

    def load_artifact(
        self, report_id: str, artifact_type: str, version: int
    ) -> dict[str, Any] | None:
        row = self.connection.execute(
            """SELECT payload_json FROM artifacts
               WHERE report_id = ? AND artifact_type = ? AND version = ?""",
            (report_id, artifact_type, version),
        ).fetchone()
        return None if row is None else json.loads(row["payload_json"])

    def create_run(self, run_id: str, report_id: str) -> None:
        require_text(run_id, "run_id")
        self._ensure_report(report_id)
        self.connection.execute(
            "INSERT INTO runs(run_id, report_id) VALUES (?, ?)", (run_id, report_id)
        )
        self.connection.commit()

    def append_event(
        self, run_id: str, event_type: str, payload: Mapping[str, Any]
    ) -> int:
        require_text(event_type, "event_type")
        cursor = self.connection.execute(
            "INSERT INTO audit_events(run_id, event_type, payload_json) VALUES (?, ?, ?)",
            (run_id, event_type, json.dumps(dict(payload), ensure_ascii=False, sort_keys=True)),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def events(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            """SELECT event_id, event_type, payload_json, created_at
               FROM audit_events WHERE run_id = ? ORDER BY event_id""",
            (run_id,),
        ).fetchall()
        return [
            {
                "event_id": row["event_id"],
                "event_type": row["event_type"],
                "payload": json.loads(row["payload_json"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def record_stage_attempt(
        self, run_id: str, stage: str, attempt: int, status: str
    ) -> bool:
        require_text(stage, "stage")
        require_text(status, "status")
        if attempt < 1:
            raise ValueError("attempt must be positive")
        cursor = self.connection.execute(
            """INSERT OR IGNORE INTO stage_attempts(run_id, stage, attempt, status)
               VALUES (?, ?, ?, ?)""",
            (run_id, stage, attempt, status),
        )
        self.connection.commit()
        return cursor.rowcount == 1

    def stage_attempt_count(self, run_id: str) -> int:
        row = self.connection.execute(
            "SELECT COUNT(*) AS count FROM stage_attempts WHERE run_id = ?", (run_id,)
        ).fetchone()
        return int(row["count"])

    def record_usage(
        self,
        run_id: str,
        stage: str,
        input_tokens: int,
        output_tokens: int,
        attempt: int = 1,
        model: str = "",
    ) -> bool:
        require_text(stage, "stage")
        require_non_negative(input_tokens, "input_tokens")
        require_non_negative(output_tokens, "output_tokens")
        if attempt < 1:
            raise ValueError("attempt must be positive")
        cursor = self.connection.execute(
            """INSERT OR IGNORE INTO model_usage(
                   run_id, stage, attempt, input_tokens, output_tokens, model
               ) VALUES (?, ?, ?, ?, ?, ?)""",
            (run_id, stage, attempt, input_tokens, output_tokens, model),
        )
        self.connection.commit()
        return cursor.rowcount == 1

    def total_tokens(self, run_id: str) -> int:
        row = self.connection.execute(
            """SELECT COALESCE(SUM(input_tokens + output_tokens), 0) AS total
               FROM model_usage WHERE run_id = ?""",
            (run_id,),
        ).fetchone()
        return int(row["total"])

    def record_human_decision(self, decision: HumanDecision) -> int:
        self._ensure_report(decision.report_id)
        cursor = self.connection.execute(
            """INSERT INTO human_decisions(
                   report_id, decision, reviewer_id, comment, version
               ) VALUES (?, ?, ?, ?, ?)""",
            (
                decision.report_id,
                decision.decision,
                decision.reviewer_id,
                decision.comment,
                decision.version,
            ),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def human_decisions(self, report_id: str) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            """SELECT decision_id, decision, reviewer_id, comment, version, created_at
               FROM human_decisions WHERE report_id = ? ORDER BY decision_id""",
            (report_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def record_execution_reference(
        self, report_id: str, execution_id: str, source: str, result_ref: str
    ) -> None:
        self._ensure_report(report_id)
        require_text(execution_id, "execution_id")
        require_text(source, "source")
        require_text(result_ref, "result_ref")
        self.connection.execute(
            """INSERT INTO execution_references(
                   execution_id, report_id, source, result_ref
               ) VALUES (?, ?, ?, ?)""",
            (execution_id, report_id, source, result_ref),
        )
        self.connection.commit()

    def execution_reference(self, execution_id: str) -> dict[str, Any] | None:
        row = self.connection.execute(
            """SELECT execution_id, report_id, source, result_ref, created_at
               FROM execution_references WHERE execution_id = ?""",
            (execution_id,),
        ).fetchone()
        return None if row is None else dict(row)

    def record_review_package(
        self, report_id: str, package_hash: str, payload: Mapping[str, Any]
    ) -> None:
        self._ensure_report(report_id)
        require_text(package_hash, "package_hash")
        encoded = json.dumps(dict(payload), ensure_ascii=False, sort_keys=True)
        self.connection.execute(
            """INSERT INTO review_packages(package_hash, report_id, payload_json)
               VALUES (?, ?, ?)""",
            (package_hash, report_id, encoded),
        )
        self.connection.commit()

    def latest_review_package_hash(self, report_id: str) -> str | None:
        row = self.connection.execute(
            """SELECT package_hash FROM review_packages
               WHERE report_id = ? ORDER BY rowid DESC LIMIT 1""",
            (report_id,),
        ).fetchone()
        return None if row is None else str(row["package_hash"])

    def record_review_package_decision(
        self,
        *,
        report_id: str,
        package_hash: str,
        decision: str,
        reviewer_id: str,
        comment: str = "",
    ) -> int:
        require_text(decision, "decision")
        require_text(reviewer_id, "reviewer_id")
        if self.latest_review_package_hash(report_id) != package_hash:
            raise ValueError("decision package hash is stale or unknown")
        cursor = self.connection.execute(
            """INSERT INTO review_package_decisions(
                   report_id, package_hash, decision, reviewer_id, comment
               ) VALUES (?, ?, ?, ?, ?)""",
            (report_id, package_hash, decision, reviewer_id, comment),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def review_package_decisions(self, report_id: str) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            """SELECT decision_id, package_hash, decision, reviewer_id, comment, created_at
               FROM review_package_decisions
               WHERE report_id = ? ORDER BY decision_id""",
            (report_id,),
        ).fetchall()
        return [dict(row) for row in rows]
