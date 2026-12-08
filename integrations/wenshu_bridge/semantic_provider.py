"""Pinned, scoped business definitions for native tools; no backend or DB access."""
from copy import deepcopy
from datetime import date
import hashlib
import json
from pathlib import Path
from urllib.parse import quote

from core.semantics.definitions import validate_definition_context
from core.semantics.projection import project_content, project_entries
from core.semantics.terms import alias_key
from core.semantics.validation import bounded_json, fingerprint, nonempty_text, sha256_text

PREFIX = "databoat-definition:"
FORMAT = "databoat.native-business-definitions.v1"


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate snapshot JSON key")
        result[key] = value
    return result


def _strings(value, name):
    if not isinstance(value, list) or not value or any(
            not isinstance(x, str) or not x.strip() for x in value):
        raise ValueError("Explicit definition " + name + " required")
    return value


class BusinessDefinitionProvider:
    """Read one administrator-pinned export, never a path supplied by a question.

    The trusted exporter must select current versions before pinning this file.
    Each use verifies the file again; changing or revoking the source repository
    requires a fresh server-controlled export/pin, not an automatic retry.
    """
    def __init__(self, snapshot_path, expected_sha256, *, report_context, current_guard=None):
        sha256_text(expected_sha256)
        if current_guard is not None and not callable(current_guard):
            raise TypeError("Trusted current-definition guard must be callable")
        self._current_guard = current_guard
        self._path = Path(snapshot_path).resolve()
        self.snapshot_sha256 = expected_sha256
        self.report_context = validate_definition_context(report_context)
        self.consumption_metadata = []
        self._load()

    def _load(self):
        if self._current_guard is not None and self._current_guard() is False:
            raise ValueError("Current definition guard rejected the snapshot")
        with self._path.open("rb") as stream:
            raw = stream.read(32 * 1024 * 1024 + 1)
        if len(raw) > 32 * 1024 * 1024:
            raise ValueError("Definition snapshot byte budget exceeded")
        if hashlib.sha256(raw).hexdigest() != self.snapshot_sha256:
            raise ValueError("Definition snapshot fingerprint changed")
        try:
            value = json.loads(raw.decode("utf8"), object_pairs_hook=_unique)
        except (UnicodeError, json.JSONDecodeError) as error:
            raise ValueError("Invalid definition snapshot JSON") from error
        required = {"format", "report_context", "entries", "conflicts"}
        if not isinstance(value, dict) or set(value) != required or value["format"] != FORMAT:
            raise ValueError("Explicit native definition snapshot format required")
        if validate_definition_context(value["report_context"]) != self.report_context:
            raise ValueError("Definition snapshot report context differs")
        if value["conflicts"] != []:
            raise ValueError("Conflicting definitions cannot enter native tools")
        entries = value["entries"]
        projected = project_entries(entries)
        seen = set()
        when = date.fromisoformat(self.report_context["on_date"])
        topics = []
        for original, visible in zip(entries, projected["entries"]):
            identity = original["entry_id"]
            if identity in seen:
                raise ValueError("Duplicate definition entry identity")
            seen.add(identity)
            if (original.get("definition_reuse_approved") is not True
                    or original.get("business_approved") is not False
                    or original.get("physical_execution_approved") is not False
                    or not set(self.report_context["report_ids"]) <= set(_strings(original.get("report_ids"), "reports"))
                    or not set(_strings(original.get("scope"), "scope")) <= set(self.report_context["scope"])):
                raise ValueError("Definition is outside the explicit report context")
            try:
                if (date.fromisoformat(original["valid_from"]) > when
                        or original.get("valid_until") and when > date.fromisoformat(original["valid_until"])):
                    raise ValueError("Definition is outside its validity interval")
            except (KeyError, TypeError) as error:
                raise ValueError("Definition validity interval required") from error
            binding = original.get("technical_binding")
            if (not isinstance(binding, dict) or binding.get("status") not in {"pending", "not_required"}
                    or binding.get("physical_refs") != []):
                raise ValueError("Business definitions cannot authorize physical mappings")
            statement = visible["content"].get("statement") or visible["content"].get("definition")
            nonempty_text(statement, "business definition statement")
            # Use the same projection guard for visible identity/context strings.
            for text in (visible["entry_id"], visible["term"], *visible["scope"]):
                project_content({"statement": text})
            topic = dict(id=PREFIX + quote(identity, safe=""), title=visible["term"],
                         statement=statement, content=deepcopy(visible["content"]),
                         scope=deepcopy(visible["scope"]),
                         definition_kind=visible["kind"],
                         technical_binding={"status": binding["status"]},
                         shared_approval={"system": "core.business_definitions", "status": "approved"},
                         entry_id=identity, version=visible["version"], entry_sha256=visible["sha256"],
                         snapshot_sha256=self.snapshot_sha256,
                         physical_execution_approved=False, business_approved=False)
            aliases = visible.get("aliases", [])
            if not isinstance(aliases, list) or any(not isinstance(x, str) for x in aliases):
                raise ValueError("Explicit definition aliases required")
            if not any(original["term"] == term or alias_key(term) in {
                    alias_key(alias) for alias in aliases}
                    for term in self.report_context["terms"]):
                raise ValueError("Definition term is outside the explicit report context")
            topic["terms"] = [visible["term"], *aliases]
            topics.append(topic)
        bounded_json(topics, byte_limit=262144)
        return topics, projected["sha256"]

    def verify_snapshot(self):
        """Revalidate current authorization and byte pin without preparing a tool result."""
        self._load()

    def _usage(self, topics, projection_sha256, consumer):
        receipt = dict(format="databoat.native-definition-consumption.v1", consumer=consumer,
                       stage="tool_result_prepared", model_input_observed=False,
                       snapshot_sha256=self.snapshot_sha256,
                       projection_sha256=projection_sha256,
                       payload_sha256=fingerprint(topics),
                       report_context_sha256=fingerprint(self.report_context),
                       entries=[dict(entry_id=x["entry_id"], version=x["version"], sha256=x["entry_sha256"])
                                for x in topics],
                       physical_execution_approved=False, business_approved=False)
        receipt["sha256"] = fingerprint(receipt)
        self.consumption_metadata.append(deepcopy(receipt))
        return receipt

    def search(self, query):
        nonempty_text(query, "semantic search query")
        if len(query) > 32000:
            raise ValueError("Semantic search query budget exceeded")
        topics, projection = self._load()
        normalized = query.casefold().strip()
        selected = [x for x in topics if any(
            normalized in text.casefold() or text.casefold() in normalized
            for text in [*x["terms"], json.dumps(x["content"], ensure_ascii=False)])]
        return {"topics": deepcopy(selected),
                "shared_definition_usage": self._usage(selected, projection, "native.search_semantics")}

    def read_topic(self, topic_id):
        topics, projection = self._load()
        for topic in topics:
            if topic["id"] == topic_id:
                result = deepcopy(topic)
                result["shared_definition_usage"] = self._usage([topic], projection, "native.read_topic")
                return result
        raise ValueError("Unknown shared definition topic")
