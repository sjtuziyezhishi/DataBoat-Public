"""Build sanitized retrieval clues from a report manifest and request."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import re

from report_agent.domain.validation import require_text


DOMAIN_TERMS = (
    "应收", "应付", "客户", "供应商", "账龄", "到期", "日期", "组织", "区域",
    "金额", "币种", "收款", "出货", "发票", "信用", "月份",
    "库存", "库龄", "物料", "仓库", "成本", "销售", "订单",
)
ASCII_TOKEN = re.compile(r"[A-Za-z0-9]+")
STOP_TERMS = {
    "dbo", "schema", "dates", "date", "code",
    "num", "if", "len", "and", "in", "t", "erp",
    "select", "top", "from", "where", "join", "left", "right", "inner",
    "outer", "on", "as", "by", "group", "order", "asc", "desc", "case",
    "when", "then", "else", "end", "cast", "convert", "is", "not", "null",
    "sum", "count", "avg", "min", "max", "varchar", "nvarchar", "char",
    "int", "float", "real", "decimal", "numeric", "a", "b", "c", "n",
}

# Cross-version business concepts.  These aliases are intentionally small and
# domain-level: they normalize U8 report identifiers and U9 logical attributes
# without claiming that any two physical columns are an approved mapping.
SEMANTIC_ALIASES = {
    "customer": (
        "customer", "terminalcus", "accruecust", "paycust", "shiptocust",
        "remitcust", "notecust", "客户",
    ),
    "date": ("date", "maturity", "effectiveon", "日期", "到期"),
    "aging": ("aging", "age", "maturity", "账龄", "到期"),
    "currency": ("currency", "cexch", "bc", "币种", "币别"),
    "money": ("money", "amount", "fee", "金额"),
    "balance": ("balance", "outstanding", "outstandingamount", "unreceived", "unpaid", "余额", "未收"),
    "receivable_balance": ("outstanding", "unreceived", "未收应收", "应收余额"),
    "rate": ("rate", "exrate", "dnflat", "汇率"),
    "status": ("status", "effective", "isdelete", "状态", "有效", "删除"),
    "invoice": ("invoice", "arbill", "receivable", "receivables", "应收", "发票"),
    "receipt": ("receipt", "recbill", "income", "writeoff", "收款", "回款", "核销"),
    "region": ("region", "territory", "area", "区域", "地区"),
    "country": ("country", "国家", "国别"),
    "inventory": ("inventory","whqoh","onhand","库存"),
    "item": ("itemmaster","cinvcode","cinvname","物料","存货"),
    "warehouse": ("warehouse","cwhcode","cwhname","仓库"),
    "cost": ("cost","icost","成本"),
    "sales_order": ("salesorder","somain","sodetails","销售订单"),
    "purchase_order": ("purchaseorder","purchase_order","popomain","po_pomain","podetails","poline","cpoid","dpodate","采购订单","采购合同"),
    "supplier": ("supplier","vendor","cvencode","cvenname","供应商"),
    "organization": ("organization","org","组织","公司"),
    "approval": ("approval","approvedby","verifystate","iverifystateex","cverifier","cstate","审核","审批"),
    "bom": ("bom","opcomponent","bomcomponent","bommaster","物料清单"),
    "delivery": ("deliverynote","delivery_note","arrivalvouch","送货单","到货单"),
}


def semantic_terms(*values: str) -> set[str]:
    """Return business-slot labels only; never infer a physical mapping."""
    # Keep lexical boundaries. Joining SQL aliases and qualified identifiers can
    # invent finance concepts: b.cVenCode -> bcvencode previously matched BC.
    original = " ".join(str(value or "") for value in values)
    blob = original.casefold()
    words = set()
    identifiers = ASCII_TOKEN.findall(original)
    for identifier in identifiers:
        words.add(identifier.casefold())
        split = re.sub(r'([A-Z]+)([A-Z][a-z])', r'\1 \2', identifier)
        split = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', split)
        words.update(part.casefold() for part in split.split())
    def matches(alias):
        alias = alias.casefold()
        if alias.isascii() and len(alias) <= 4:
            return alias in words
        normalized = re.sub(r'[^a-z0-9\u4e00-\u9fff]+', '', alias)
        return alias in blob or any(normalized in word for word in words)
    return {
        slot for slot, aliases in SEMANTIC_ALIASES.items()
        if any(matches(alias) for alias in aliases)
    }


@dataclass(frozen=True)
class ReportClues:
    report_id: str
    manifest_hash: str
    source_hash: str
    terms: tuple[str, ...]
    table_terms: tuple[str, ...]

    def to_dict(self):
        return asdict(self)


def _tokens(value: str) -> set[str]:
    result = {token.casefold() for token in ASCII_TOKEN.findall(value)}
    result.update(term for term in DOMAIN_TERMS if term in value)
    result.update(semantic_terms(value))
    stripped = value.strip()
    if stripped:
        result.add(stripped.casefold())
    return result - STOP_TERMS


def _table_term(value: str) -> str:
    return value.replace("[", "").replace("]", "").split(".")[-1].strip().casefold()


def build_report_clues(path: str | Path, request_text: str) -> ReportClues:
    require_text(request_text, "request_text")
    source = Path(path)
    try:
        raw = source.read_bytes()
        value = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid report manifest") from exc
    if not isinstance(value, dict) or value.get("manifest_version") != 1:
        raise ValueError("invalid report manifest")
    report_id = value.get("report_id")
    source_hash = value.get("source_sha256")
    datasets = value.get("datasets")
    require_text(report_id, "manifest report_id")
    require_text(source_hash, "manifest source_sha256")
    if not isinstance(datasets, list):
        raise ValueError("manifest datasets must be an array")
    terms = _tokens(request_text)
    table_terms = set()
    for dataset in datasets:
        if not isinstance(dataset, dict):
            raise ValueError("manifest dataset must be an object")
        name = dataset.get("name")
        parameters = dataset.get("parameters")
        tables = dataset.get("table_refs")
        if not isinstance(name, str) or not isinstance(parameters, list) or not isinstance(tables, list):
            raise ValueError("invalid manifest dataset")
        if not all(isinstance(item, str) for item in parameters + tables):
            raise ValueError("manifest clue values must be strings")
        terms.update(_tokens(name))
        for parameter in parameters:
            terms.update(_tokens(parameter))
        for table in tables:
            normalized = _table_term(table)
            if normalized:
                table_terms.add(normalized)
                terms.update(_tokens(normalized))
    return ReportClues(
        report_id, hashlib.sha256(raw).hexdigest(), source_hash,
        tuple(sorted(terms)), tuple(sorted(table_terms)),
    )
