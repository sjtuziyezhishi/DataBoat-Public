"""Deterministic, non-executing FineReport CPT metadata parser."""
from report_agent.ingestion.finereport_xml import parse_finereport_xml

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import xml.etree.ElementTree as ET


class CPTParseError(ValueError):
    pass


@dataclass(frozen=True)
class CPTDataset:
    name: str
    kind: str
    query: str
    parameters: tuple[str, ...]
    table_refs: tuple[str, ...]
    connection_name: str = ""


@dataclass(frozen=True)
class CPTReport:
    source_name: str
    sha256: str
    byte_size: int
    datasets: tuple[CPTDataset, ...]
    warnings: tuple[str, ...] = ()

    @property
    def dataset_count(self) -> int:
        return len(self.datasets)

    @property
    def sql_query_count(self) -> int:
        return sum(dataset.kind == "sql" for dataset in self.datasets)


_IDENTIFIER_PART = r'(?:\[(?:[^\]]|\]\])+\]|"(?:[^"]|"")+"|[\w#$@]+)'
_TABLE_REF = re.compile(
    rf"(?is)\b(?:from|join)\s+({_IDENTIFIER_PART}(?:\s*\.\s*(?:{_IDENTIFIER_PART})?)*)"
)
_IDENTIFIER_TOKEN = re.compile(_IDENTIFIER_PART)
_ALIAS_THEN_DOT = re.compile(rf"(?is)^\s*(?:AS\s+)?{_IDENTIFIER_PART}\s*\.")
_INLINE_PARAMETER = re.compile(r"\$\{([^}]+)\}")
_EXPRESSION_IDENTIFIER = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\b")


def _clean_identifier(value: str) -> str:
    parts = []
    previous_end = 0
    for match in _IDENTIFIER_TOKEN.finditer(value):
        if parts:
            parts.extend([""] * (value[previous_end:match.start()].count(".") - 1))
        part = match.group()
        if part.startswith("["):
            part = part[1:-1].replace("]]", "]")
        elif part.startswith('"'):
            part = part[1:-1].replace('""', '"')
        parts.append(part)
        previous_end = match.end()
    return ".".join(parts)


def _table_candidates(query: str) -> tuple[tuple[str, ...], bool]:
    """Lexical hints only; never flatten an alias into a physical identifier."""
    refs, ambiguous = set(), False
    for match in _TABLE_REF.finditer(query):
        if match.group(1).rstrip().endswith(".") or _ALIAS_THEN_DOT.match(query[match.end():]):
            ambiguous = True
            continue
        refs.add(_clean_identifier(match.group(1)))
    return tuple(sorted(refs)), ambiguous


def _dataset_parameters(node: ET.Element, query: str) -> tuple[str, ...]:
    values = set()
    for expression in _INLINE_PARAMETER.findall(query):
        expression = expression.strip()
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", expression):
            values.add(expression)
            continue
        scrubbed = re.sub(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"", " ", expression)
        functions = {
            match.group(1).casefold()
            for match in re.finditer(
                r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(", scrubbed
            )
        }
        ignored = functions | {"true", "false", "null", "and", "or", "not"}
        values.update(
            identifier for identifier in _EXPRESSION_IDENTIFIER.findall(scrubbed)
            if identifier.casefold() not in ignored
        )
    for parameter in node.findall(".//Parameter"):
        attributes = parameter.find("Attributes")
        name = parameter.attrib.get("name", "").strip() or (attributes.get("name", "").strip() if attributes is not None else "")
        if name:
            values.add(name)
    return tuple(sorted(values))


def parse_cpt(path: str | Path, max_bytes: int = 16 * 1024 * 1024) -> CPTReport:
    source = Path(path)
    try:
        byte_size = source.stat().st_size
    except OSError as exc:
        raise CPTParseError(f"cannot read CPT metadata: {exc}") from exc
    if byte_size > max_bytes:
        raise CPTParseError(f"CPT exceeds maximum size of {max_bytes} bytes")

    try:
        raw = source.read_bytes()
    except OSError as exc:
        raise CPTParseError(f"cannot read CPT: {exc}") from exc
    upper_prefix = raw[:4096].upper()
    if b"<!DOCTYPE" in upper_prefix or b"<!ENTITY" in upper_prefix:
        raise CPTParseError("DTD and entity declarations are not allowed")
    try:
        root = parse_finereport_xml(raw)
    except (ET.ParseError, ValueError) as exc:
        raise CPTParseError(f"invalid CPT XML: {exc}") from exc

    datasets = []
    warnings = []
    for index, node in enumerate(root.findall(".//TableData"), start=1):
        name = node.attrib.get("name", "").strip() or f"unnamed-{index}"
        query_node = node.find("Query")
        query = "" if query_node is None else "".join(query_node.itertext()).strip()
        kind = "sql" if query else "non_sql"
        refs, ambiguous = _table_candidates(query)
        if ambiguous:
            warnings.append(f"dataset {index}: ambiguous multipart reference; no physical name inferred")
        datasets.append(
            CPTDataset(
                name=name,
                kind=kind,
                query=query,
                parameters=_dataset_parameters(node, query),
                table_refs=refs,
                connection_name=(node.findtext("Connection/DatabaseName") or "").strip(),
            )
        )
    if not datasets:
        warnings.append("no TableData elements found")
    return CPTReport(
        source_name=source.name,
        sha256=hashlib.sha256(raw).hexdigest(),
        byte_size=byte_size,
        datasets=tuple(datasets),
        warnings=tuple(warnings),
    )
