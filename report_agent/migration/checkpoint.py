"""Atomic, input-bound checkpoints for long M1 experiment runs."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile

from report_agent.domain.validation import require_text


class CheckpointStore:
    def __init__(self, path: str | Path, *, input_hash: str, controls: dict):
        self.path = Path(path)
        require_text(input_hash, "input_hash")
        self.input_hash = input_hash
        self.controls = dict(controls)
        if self.path.exists():
            self._value = json.loads(self.path.read_text(encoding="utf-8"))
            if self._value.get("input_hash") != input_hash:
                raise ValueError("checkpoint input hash differs from frozen input hash")
            if self._value.get("controls") != self.controls:
                raise ValueError("checkpoint controls differ from frozen controls")
        else:
            self._value = {
                "version": 1,
                "input_hash": input_hash,
                "controls": self.controls,
                "items": {},
                "database_accessed": False,
                "sql_executed": False,
            }
            self._write()

    def completed_ids(self) -> set[str]:
        return set(self._value["items"])

    def record(self, item_id: str, payload: dict) -> None:
        require_text(item_id, "item_id")
        if not isinstance(payload, dict):
            raise TypeError("checkpoint payload must be an object")
        self._value["items"][item_id] = dict(payload)
        self._write()

    def to_dict(self) -> dict:
        return json.loads(json.dumps(self._value, ensure_ascii=False))

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(
            prefix=f".{self.path.name}.", suffix=".tmp", dir=str(self.path.parent)
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                json.dump(self._value, stream, ensure_ascii=False, sort_keys=True, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
