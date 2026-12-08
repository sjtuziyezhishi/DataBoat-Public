"""Non-executing structural inventory of FineReport definitions and references.

This is a dependency audit, not a proof that unreferenced SQL is unused or that
all formula/chart dependencies have been understood.
"""
from report_agent.ingestion.finereport_xml import parse_finereport_xml

from collections import Counter
import hashlib
from pathlib import Path
import xml.etree.ElementTree as ET

from .cpt import CPTParseError, parse_cpt


def audit_cpt_dependencies(path: str | Path) -> dict:
    source = Path(path)
    parsed = parse_cpt(source)
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != parsed.sha256:
        raise CPTParseError("CPT changed during dependency audit")
    root = parse_finereport_xml(raw)
    definitions = list(root.findall("./TableDataMap/TableData"))
    legacy_ids = {
        id(node): f"dataset-{index:03d}"
        for index, node in enumerate(root.findall(".//TableData"), 1)
    }
    counts = Counter(node.get("name", "").strip() for node in definitions)
    references = []
    field_references = []
    named_reference_count = 0

    def add_reference(name: str, kind: str, scope: str, sheet: str) -> None:
        name = name.strip()
        if not name:
            return
        count = counts[name]
        references.append({
            "name": name, "kind": kind, "scope": scope, "sheet_name": sheet,
            "resolution": "resolved" if count == 1 else "ambiguous" if count else "missing",
        })

    def walk(node: ET.Element, scope: str = "workbook", sheet: str = "") -> None:
        nonlocal named_reference_count
        if node.tag == "TableDataMap":
            return  # SQL bodies and definitions are not template references.
        if node.tag == "Report":
            scope, sheet = "sheet", node.get("name", "")
        elif node.tag == "ReportParameterAttr":
            scope, sheet = "parameters", ""
        if "dsName" in node.attrib:
            add_reference(node.attrib["dsName"], "dsName_attribute", scope, sheet)
            name = node.attrib['dsName'].strip()
            column = node.get('columnName', '').strip()
            if name and column:
                field_references.append({
                    'name': name, 'column_name': column,
                    'scope': scope, 'sheet_name': sheet,
                    'resolution': 'resolved' if counts[name] == 1 else 'ambiguous' if counts[name] else 'missing',
                })
        if node.tag == "TableData" and node.get("class", "").endswith(".NameTableData"):
            named_reference_count += 1
            add_reference(node.findtext("Name", ""), "named_table_reference", scope, sheet)
        for child in node:
            walk(child, scope, sheet)

    walk(root)
    template_literals = {}
    for report in root.findall('./Report'):
        values=[]
        for node in report.findall('.//CellElement/O'):
            text=(node.text or '').strip()
            if not list(node) and text and not text.startswith('=') and text not in values:
                values.append(text)
        template_literals[report.get('name','')]=values
    result_definitions = []
    for index, node in enumerate(definitions, 1):
        name = node.get("name", "").strip()
        refs = [ref for ref in references if ref["name"] == name]
        query = node.find("Query")
        is_sql = query is not None and bool("".join(query.itertext()).strip())
        result_definitions.append({
            "definition_ordinal": index, "name": name,
            "legacy_dataset_id": legacy_ids[id(node)],
            "kind": "sql" if is_sql else "non_sql",
            "direct_reference_count": len(refs),
            "direct_sheet_names": sorted({ref["sheet_name"] for ref in refs if ref["scope"] == "sheet"}),
            "parameter_reference_count": sum(ref["scope"] == "parameters" for ref in refs),
            "usage_status": "structured_reference_observed" if refs else "no_structured_reference_observed",
        })
    return {
        "source_sha256": parsed.sha256,
        "definition_count": len(definitions),
        "sql_definition_count": sum(item["kind"] == "sql" for item in result_definitions),
        "named_reference_count": named_reference_count,
        "sheet_names": [node.get("name", "") for node in root.findall("./Report")],
        "template_literals": template_literals,
        "template_literal_scope": "Authored literal cell text only; visibility and correctness are not certified, formulas are not executed.",
        "definitions": result_definitions, "references": references,
        "field_references": field_references,
        "unresolved_reference_names": sorted({ref["name"] for ref in references if ref["resolution"] == "missing"}),
        "duplicate_definition_names": sorted(name for name, count in counts.items() if count > 1),
        "limitations": "Structured dsName and NameTableData references only; formula, script, plugin and external dependencies require separate validation. No direct reference does not prove unused.",
        "database_accessed": False, "model_called": False,
    }
