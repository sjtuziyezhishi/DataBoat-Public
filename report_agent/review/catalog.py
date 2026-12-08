"""Physical-only review catalog; never import a generation pack or QueryPlan.

Catalog hashes bind inputs, not correctness or independence of acquisition. The
caller must collect this snapshot independently of generation's chosen paths.
"""
import hashlib
import json
import re


FORMAT = "evoquery.independent-review-catalog.v1"
_FIELDS = {"format", "collected_at", "source_catalog_hash", "source_snapshot_sha256", "records", "catalog_hash"}
_RECORD_FIELDS = {"ref_id", "kind", "physical_identifier", "data_type", "is_nullable"}
_TRANSPORT_COLUMNS = ["kind", "physical_identifier", "data_type", "is_nullable"]


def pack_review_catalog_records(catalog):
    """Lossless wire format, not selection, summarization or field truncation."""
    review_catalog_refs(catalog)
    packed = {"format": "evoquery.review-physical-rows.v1",
              "columns": list(_TRANSPORT_COLUMNS),
              "rows": [[record[key] for key in _TRANSPORT_COLUMNS]
                       for record in catalog["records"]],
              "ref_id_rule": "schema:u9:{kind}:{physical_identifier}"}
    if unpack_review_catalog_records(packed) != catalog["records"]:
        raise ValueError("review catalog transport must preserve every record")
    return packed


def unpack_review_catalog_records(packed):
    if (packed.get("format") != "evoquery.review-physical-rows.v1"
            or packed.get("columns") != _TRANSPORT_COLUMNS
            or packed.get("ref_id_rule") != "schema:u9:{kind}:{physical_identifier}"):
        raise ValueError("unsupported review catalog transport")
    records = []
    for row in packed["rows"]:
        if len(row) != len(_TRANSPORT_COLUMNS):
            raise ValueError("incomplete physical catalog row")
        record = dict(zip(_TRANSPORT_COLUMNS, row))
        record["ref_id"] = f"schema:u9:{record['kind']}:{record['physical_identifier']}"
        records.append(record)
    return records


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def review_catalog_refs(catalog):
    if not isinstance(catalog, dict) or set(catalog) != _FIELDS or catalog.get("format") != FORMAT:
        raise ValueError("an independent physical review catalog is required")
    for key in ("source_catalog_hash", "source_snapshot_sha256", "catalog_hash"):
        if not isinstance(catalog[key], str) or not re.fullmatch(r"[a-f0-9]{64}", catalog[key]):
            raise ValueError("review catalog hashes required")
    if not isinstance(catalog["collected_at"], str) or not catalog["collected_at"].strip():
        raise ValueError("review catalog collection time required")
    unsigned = {key: value for key, value in catalog.items() if key != "catalog_hash"}
    if _digest(unsigned) != catalog["catalog_hash"]:
        raise ValueError("review catalog hash mismatch")
    records = catalog["records"]
    if not isinstance(records, list) or not records:
        raise ValueError("complete physical review records required")
    refs = []
    for record in records:
        if not isinstance(record, dict) or set(record) != _RECORD_FIELDS:
            raise ValueError("only physical review record fields allowed")
        kind, physical = record["kind"], record["physical_identifier"]
        if kind not in {"table", "column"} or not isinstance(physical, str) or not physical.startswith("dbo."):
            raise ValueError("dbo physical review identifiers required")
        if record["ref_id"] != f"schema:u9:{kind}:{physical}":
            raise ValueError("physical review reference does not match identifier")
        if kind == "column" and (
            not isinstance(record["data_type"], str) or not record["data_type"]
            or type(record["is_nullable"]) is not bool
        ):
            raise ValueError("column type and nullability required")
        if kind == "table" and (record["data_type"] is not None or record["is_nullable"] is not None):
            raise ValueError("table record cannot carry column metadata")
        refs.append(record["ref_id"])
    if len(set(refs)) != len(refs):
        raise ValueError("duplicate physical review references")
    return tuple(refs)


def build_review_catalog(snapshot):
    if not isinstance(snapshot, dict) or snapshot.get("format") != "evoquery.live-schema-evidence.v1":
        raise ValueError("independently collected live physical schema required")
    tables, records, columns = snapshot.get("tables"), [], 0
    if not isinstance(tables, list) or not tables or snapshot.get("table_count") != len(tables):
        raise ValueError("complete table inventory required")
    for table in tables:
        if table.get("verified_in_database") is not True or table.get("schema_name") != "dbo":
            raise ValueError("verified dbo physical table required")
        physical = "dbo." + table["table_name"]
        if table.get("physical_identifier") != physical or table.get("ref_id") != "schema:u9:table:" + physical:
            raise ValueError("table physical identity mismatch")
        records.append(dict(ref_id=table["ref_id"], kind="table", physical_identifier=physical,
                            data_type=None, is_nullable=None))
        fields = table.get("columns")
        if not isinstance(fields, list) or not fields:
            raise ValueError("complete nonempty table columns required")
        for column in fields:
            target = physical + "." + column["column_name"]
            if column.get("verified_in_database") is not True or column.get("physical_identifier") != target:
                raise ValueError("verified physical column required")
            records.append(dict(ref_id=column["ref_id"], kind="column", physical_identifier=target,
                                data_type=column.get("data_type"), is_nullable=column.get("is_nullable")))
            columns += 1
    if snapshot.get("column_count") != columns:
        raise ValueError("complete column inventory required")
    catalog = dict(format=FORMAT, collected_at=snapshot.get("collected_at"),
                   source_catalog_hash=snapshot.get("source_catalog_hash"),
                   source_snapshot_sha256=_digest(snapshot), records=records)
    catalog["catalog_hash"] = _digest(catalog)
    review_catalog_refs(catalog)
    return catalog
