"""Non-executing reader for an explicitly exported U8 CHM HTML directory."""

from __future__ import annotations

from dataclasses import dataclass
from collections import Counter
import hashlib
from html.parser import HTMLParser
from pathlib import Path
import re

from report_agent.evidence.index import EvidenceRecord


class U8SchemaError(ValueError):
    pass


class _PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.table = ""
        self.version = ""
        self.page_id = ""
        self.table_text = []
        self.fields = []
        self.related = []
        self._capture = None
        self._texts = []
        self._script_depth = 0
        self._legacy_title = []
        self._legacy_table = False
        self._legacy_row = None
        self._legacy_cell = None
        self._legacy_cell_class = ""

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag in {"script", "style"}:
            self._script_depth += 1
            return
        if self._script_depth:
            return
        css_class = values.get("class", "").casefold()
        if tag == "h1" and "dxh1" in css_class:
            self._legacy_title = []
            self._capture = "legacy-title"
            self._texts = self._legacy_title
        if tag == "table" and "columnlisttable" in css_class:
            self._legacy_table = True
        if tag == "tr" and self._legacy_table:
            self._legacy_row = []
        if tag == "td" and self._legacy_row is not None:
            self._legacy_cell = []
            self._legacy_cell_class = css_class
        if values.get("data-table"):
            self.table = values["data-table"].strip()
            self._capture, self._texts = "table", []
        elif values.get("data-field"):
            self._capture, self._texts = values["data-field"].strip(), []
        if values.get("data-related-table"):
            self.related.append(values["data-related-table"].strip())

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self._script_depth:
            self._script_depth -= 1
            return
        if tag == "td" and self._legacy_cell is not None:
            self._legacy_row.append((self._legacy_cell_class, " ".join(self._legacy_cell).strip()))
            self._legacy_cell = None
        elif tag == "tr" and self._legacy_row is not None:
            link = next((text for css, text in self._legacy_row if "linkcell" in css), "")
            description = next((text for css, text in self._legacy_row if "descriptioncell" in css), "")
            if link:
                name = re.sub(r"\s*\([^)]*\)\s*$", "", link).strip()
                if name:
                    self.fields.append((name, f"{name} {description}".strip()))
            self._legacy_row = None
        elif tag == "table" and self._legacy_table:
            self._legacy_table = False
        elif tag == "h1" and self._capture == "legacy-title":
            title = " ".join(self._legacy_title).replace("\xa0", " ").strip()
            match = re.search(r"([^\s]+)\s+Table\b", title, re.IGNORECASE)
            if match:
                self.table = match.group(1)
                version = re.search(r"\[(U\d+)\]", title, re.IGNORECASE)
                self.version = version.group(1).upper() if version else ""
                self.table_text = [title]
            self._capture, self._texts = None, []
            return
        if self._script_depth or self._capture is None:
            return
        if (self._capture == "table" and tag in {"h1", "h2"}) or (
            self._capture != "table" and tag == "tr"
        ):
            text = " ".join(part for part in self._texts if part).strip()
            if self._capture == "table":
                self.table_text = [text]
            else:
                self.fields.append((self._capture, text))
            self._capture, self._texts = None, []

    def handle_data(self, data):
        if self._legacy_cell is not None and not self._script_depth and data.strip():
            self._legacy_cell.append(data.strip())
        if not self._script_depth and self._capture is not None and data.strip():
            self._texts.append(data.strip())


@dataclass(frozen=True)
class U8SchemaResult:
    records: tuple[EvidenceRecord, ...]
    source_hash: str
    coverage_complete: bool
    warnings: tuple[str, ...]


def read_u8_export(directory: str | Path) -> U8SchemaResult:
    root = Path(directory).resolve()
    if not root.is_dir():
        raise U8SchemaError("U8 export directory does not exist")
    pages = sorted(root.rglob("*.html")) + sorted(root.rglob("*.htm"))
    digest = hashlib.sha256()
    parsed = []
    table_page_count = 0
    for page in pages:
        if page.is_symlink():
            raise U8SchemaError("U8 export symlink is not allowed")
        resolved = page.resolve()
        if root not in resolved.parents:
            raise U8SchemaError("U8 export path escapes configured directory")
        try:
            raw = resolved.read_bytes()
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = raw.decode("gb18030")
        except (OSError, UnicodeDecodeError) as exc:
            raise U8SchemaError("cannot read U8 exported HTML") from exc
        digest.update(resolved.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(raw)
        lowered = raw.lower()
        if b" table</title>" in lowered or b"data-table=" in lowered:
            table_page_count += 1
        parser = _PageParser()
        parser.page_id = resolved.relative_to(root).with_suffix("").as_posix()
        parser.feed(text)
        if parser.table:
            parsed.append(parser)
    source_hash = digest.hexdigest()
    records = []
    known_tables = {parser.table for parser in parsed}
    base_identities = [
        f"{parser.table}@{parser.version}" if parser.version else parser.table
        for parser in parsed
    ]
    identity_counts = Counter(base_identities)
    for parser in parsed:
        identity = f"{parser.table}@{parser.version}" if parser.version else parser.table
        if identity_counts[identity] > 1:
            identity = f"{identity}#{parser.page_id}"
        table_ref = f"schema:u8:{identity}"
        relations = tuple(
            sorted(f"schema:u8:{name}" for name in parser.related if name in known_tables)
        )
        display = parser.table_text[0] if parser.table_text else parser.table
        records.append(EvidenceRecord(
            table_ref, "u8", parser.table, display, "", (parser.table, display), relations,
            source_hash,
        ))
        for name, text in parser.fields:
            terms = tuple(sorted({name, *(part for part in text.split() if part)}))
            records.append(EvidenceRecord(
                f"{table_ref}:{name}", "u8", name, text or name, table_ref, terms, (),
                source_hash,
            ))
    coverage_complete = bool(parsed) and len(parsed) == table_page_count
    warnings = () if coverage_complete else (
        "no supported U8 table pages found" if not parsed
        else "some U8 table pages could not be normalized",
    )
    return U8SchemaResult(
        tuple(sorted(records, key=lambda item: item.ref_id)), source_hash,
        coverage_complete, warnings,
    )
