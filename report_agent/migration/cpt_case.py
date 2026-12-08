"""Load one private FineReport CPT without exposing its SQL in public metadata."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path

from report_agent.domain.validation import require_text
from report_agent.ingestion.cpt import parse_cpt

M1_EXPECTED_TOTAL = 25
M1_EXPECTED_SQL = 20
M1_EXPECTED_UNIQUE_SQL = 20


@dataclass(frozen=True)
class SourceDatasetEvidence:
    dataset_id: str
    name: str
    kind: str
    source_sql: str
    sql_sha256: str
    parameters: tuple[str, ...]
    table_refs: tuple[str, ...]
    connection_name: str = ""


@dataclass(frozen=True)
class PrivateCPTCase:
    report_id: str
    source_name: str
    source_sha256: str
    datasets: tuple[SourceDatasetEvidence, ...]
    source_warnings: tuple[str, ...] = ()

    @property
    def sql_dataset_count(self) -> int:
        return sum(item.kind == "sql" for item in self.datasets)

    @property
    def non_sql_dataset_count(self) -> int:
        return len(self.datasets) - self.sql_dataset_count

    @property
    def unique_sql_hash_count(self) -> int:
        return len({item.sql_sha256 for item in self.datasets if item.source_sql})

    def public_audit(self) -> dict:
        return {
            "report_id": self.report_id,
            "source_name": self.source_name,
            "source_sha256": self.source_sha256,
            "dataset_count": len(self.datasets),
            "sql_dataset_count": self.sql_dataset_count,
            "non_sql_dataset_count": self.non_sql_dataset_count,
            "unique_sql_hash_count": self.unique_sql_hash_count,
            "source_warnings": list(self.source_warnings),
            "datasets": [
                {
                    "dataset_id": item.dataset_id,
                    "name": item.name,
                    "kind": item.kind,
                    "sql_sha256": item.sql_sha256,
                    "parameters": list(item.parameters),
                    "table_refs": list(item.table_refs),
                    "connection_name": item.connection_name,
                }
                for item in self.datasets
            ],
        }


def validate_m1_shape(case: PrivateCPTCase) -> None:
    checks = (
        ("total datasets", len(case.datasets), M1_EXPECTED_TOTAL),
        ("SQL datasets", case.sql_dataset_count, M1_EXPECTED_SQL),
        ("unique SQL hashes", case.unique_sql_hash_count, M1_EXPECTED_UNIQUE_SQL),
    )
    for label, actual, expected in checks:
        if actual != expected:
            raise ValueError(f"expected {expected} {label}, found {actual}")


def load_private_cpt_case(path: str | Path, *, report_id: str) -> PrivateCPTCase:
    require_text(report_id, "report_id")
    report = parse_cpt(path)
    datasets = tuple(
        SourceDatasetEvidence(
            dataset_id=f"dataset-{index:03d}",
            name=item.name,
            kind=item.kind,
            source_sql=item.query,
            sql_sha256=hashlib.sha256(item.query.encode("utf-8")).hexdigest()
            if item.query else "",
            parameters=item.parameters,
            table_refs=item.table_refs,
            connection_name=item.connection_name,
        )
        for index, item in enumerate(report.datasets, start=1)
    )
    return PrivateCPTCase(
        report_id=report_id,
        source_name=report.source_name,
        source_sha256=report.sha256,
        datasets=datasets,
        source_warnings=report.warnings,
    )
