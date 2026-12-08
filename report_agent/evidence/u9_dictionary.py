"""Streaming reader for sanitized U9 entity metadata."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

from report_agent.evidence.index import EvidenceRecord
from report_agent.evidence.clues import semantic_terms


class U9DictionaryError(ValueError):
    pass


@dataclass(frozen=True)
class U9DictionaryResult:
    records: tuple[EvidenceRecord, ...]
    source_hash: str


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _objects(path: Path, chunk_chars: int, max_object_chars: int):
    decoder = json.JSONDecoder()
    with path.open("r", encoding="utf-8") as stream:
        buffer = ""
        started = False
        ended = False
        eof = False
        while not ended:
            if not eof and len(buffer) < chunk_chars:
                part = stream.read(chunk_chars)
                eof = part == ""
                buffer += part
            buffer = buffer.lstrip()
            if not started:
                if not buffer and eof:
                    raise U9DictionaryError("U9 dictionary requires a top-level array")
                if not buffer:
                    continue
                if buffer[0] != "[":
                    raise U9DictionaryError("U9 dictionary requires a top-level array")
                buffer = buffer[1:]
                started = True
                continue
            buffer = buffer.lstrip()
            if buffer.startswith("]"):
                ended = True
                buffer = buffer[1:]
                break
            if buffer.startswith(","):
                buffer = buffer[1:]
                continue
            try:
                value, end = decoder.raw_decode(buffer)
            except json.JSONDecodeError as exc:
                if eof:
                    raise U9DictionaryError("malformed U9 dictionary") from exc
                if len(buffer) > max_object_chars:
                    raise U9DictionaryError("U9 dictionary object limit exceeded") from exc
                part = stream.read(chunk_chars)
                eof = part == ""
                buffer += part
                continue
            if end > max_object_chars:
                raise U9DictionaryError("U9 dictionary object limit exceeded")
            if not isinstance(value, dict):
                raise U9DictionaryError("U9 dictionary entries must be objects")
            yield value
            buffer = buffer[end:]
        if not ended or (buffer + stream.read()).strip():
            raise U9DictionaryError("malformed U9 dictionary")


def _terms(*values) -> tuple[str, ...]:
    return tuple(sorted({str(value).strip() for value in values if str(value or "").strip()}))


def read_u9_dictionary(
    path: str | Path,
    *,
    chunk_chars: int = 64 * 1024,
    max_object_chars: int = 8 * 1024 * 1024,
) -> U9DictionaryResult:
    source = Path(path)
    try:
        source_hash = _file_hash(source)
        entities = [item for item in _objects(source, chunk_chars, max_object_chars) if item.get("IsEntity") is True]
    except OSError as exc:
        raise U9DictionaryError("cannot read U9 dictionary") from exc
    full_names = {
        item.get("FullName") for item in entities
        if isinstance(item.get("FullName"), str) and item["FullName"].strip()
    }
    records = []
    physical_tables: dict[str, dict[str, set[str]]] = {}
    physical_columns: dict[str, dict[str, set[str] | str]] = {}
    for item in entities:
        full_name = item.get("FullName")
        if not isinstance(full_name, str) or not full_name.strip():
            raise U9DictionaryError("U9 entity is missing FullName")
        entity_ref = f"schema:u9:{full_name}"
        display = item.get("DisplayName") or full_name.rsplit(".", 1)[-1]
        table_name = item.get("DefaultTableName")
        if not isinstance(table_name, str):
            table_name = ""
        table_name = table_name.strip()
        table_ref = f"schema:u9:table:{table_name}" if table_name else ""
        attributes = item.get("Attributes") or []
        if not isinstance(attributes, list):
            raise U9DictionaryError("U9 Attributes must be an array")
        attribute_semantics = semantic_terms(*(
            " ".join((
                str(attribute.get("Name", "")),
                str(attribute.get("DisplayName", "")),
                str(attribute.get("DefaultColumnName", "")),
                str((attribute.get("DataTypeKey") or {}).get("FullName", ""))
                if isinstance(attribute.get("DataTypeKey") or {}, dict) else "",
            ))
            for attribute in attributes if isinstance(attribute, dict)
        ))
        if table_ref:
            table = physical_tables.setdefault(
                table_ref, {"terms": set(), "relations": set()}
            )
            table["terms"].update(_terms(table_name, full_name, display, *attribute_semantics))
            table["relations"].add(entity_ref)
        records.append(EvidenceRecord(
            entity_ref, "u9", full_name, str(display), "",
            _terms(
                full_name, display, item.get("ComponentName"), item.get("AssemblyName"),
                *attribute_semantics,
            ),
            (table_ref,) if table_ref else (), source_hash,
        ))
        for attribute in attributes:
            if not isinstance(attribute, dict):
                raise U9DictionaryError("U9 attribute must be an object")
            name = attribute.get("Name")
            if not isinstance(name, str) or not name.strip():
                continue
            data_type = attribute.get("DataTypeKey") or {}
            type_full = data_type.get("FullName", "") if isinstance(data_type, dict) else ""
            display_name = attribute.get("DisplayName") or name
            target = f"schema:u9:{type_full}" if type_full in full_names else ""
            column_name = attribute.get("DefaultColumnName")
            if not isinstance(column_name, str):
                column_name = ""
            column_name = column_name.strip()
            column_ref = (
                f"schema:u9:column:{table_name}.{column_name}"
                if table_name and column_name else ""
            )
            if column_ref:
                column = physical_columns.setdefault(column_ref, {
                    "name": column_name,
                    "display": str(display_name),
                    "parent": table_ref,
                    "terms": set(),
                    "relations": set(),
                })
                column["terms"].update(_terms(
                    column_name, name, display_name,
                    data_type.get("Name", "") if isinstance(data_type, dict) else "",
                    type_full,
                ))
                logical_attribute_ref = f"{entity_ref}:{name}"
                column["relations"].add(logical_attribute_ref)
                physical_tables[table_ref]["relations"].add(column_ref)
            logical_attribute_ref = f"{entity_ref}:{name}"
            if table_ref:
                physical_tables[table_ref]["relations"].add(logical_attribute_ref)
            attribute_relations = tuple(
                ref for ref in (target, column_ref, table_ref) if ref
            )
            records.append(EvidenceRecord(
                logical_attribute_ref, "u9", name, str(display_name), entity_ref,
                _terms(name, display_name, data_type.get("Name", "") if isinstance(data_type, dict) else "", type_full),
                attribute_relations, source_hash,
            ))
    for ref, value in physical_tables.items():
        table_name = ref.removeprefix("schema:u9:table:")
        records.append(EvidenceRecord(
            ref, "u9", table_name, f"{table_name} physical table", "",
            tuple(value["terms"]), tuple(value["relations"]), source_hash,
        ))
    for ref, value in physical_columns.items():
        records.append(EvidenceRecord(
            ref, "u9", str(value["name"]), str(value["display"]),
            str(value["parent"]), tuple(value["terms"]),
            tuple(value["relations"]), source_hash,
        ))
    return U9DictionaryResult(tuple(sorted(records, key=lambda item: item.ref_id)), source_hash)
