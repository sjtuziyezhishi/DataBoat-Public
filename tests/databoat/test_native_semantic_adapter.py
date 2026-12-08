"""Offline native API-shaped fixtures; no wenshu import, model or database calls."""
import hashlib
import importlib
import importlib.util
import json

import pytest

from core.semantics.validation import fingerprint


def api():
    name = "integrations.wenshu_bridge.semantic_provider"
    assert importlib.util.find_spec(name) is not None, "The native shared semantic provider is missing"
    provider = importlib.import_module(name).BusinessDefinitionProvider
    adapter = importlib.import_module(
        "integrations.wenshu_bridge.native_semantic_adapter").make_adapter_agent_class
    return provider, adapter


def entry(**changes):
    row = dict(entry_id="calendar", version=1, status="approved",
               term="calendar periods", aliases=["calendar month"], kind="term",
               concept_id="billing.calendar", domain="billing",
               report_ids=["billing"], scope=["definition:calendar"],
               valid_from="2020-01-01", content={"statement": "Periods follow calendar months."},
               technical_binding={"status": "pending", "physical_refs": []},
               definition_reuse_approved=True, business_approved=False,
               physical_execution_approved=False,
               evidence=[{"reviewer": "PRIVATE REVIEWER", "private_path": "/private/evidence"}])
    row.update(changes)
    row["sha256"] = fingerprint({k: v for k, v in row.items() if k not in {"sha256", "created_at"}})
    return row


def context(**changes):
    value = dict(report_ids=["billing"], terms=["calendar periods"],
                 on_date="2026-11-26", scope=["definition:calendar"])
    value.update(changes)
    return value


def snapshot(tmp_path, *, entries=None, report_context=None, conflicts=None):
    value = dict(format="databoat.native-business-definitions.v1",
                 report_context=report_context or context(),
                 entries=entries if entries is not None else [entry()],
                 conflicts=[] if conflicts is None else conflicts)
    path = tmp_path / "definitions.json"
    path.write_text(json.dumps(value), encoding="utf8")
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def provider(tmp_path, **options):
    Provider, _ = api()
    path, digest = snapshot(tmp_path, **options)
    return Provider(path, digest, report_context=context()), path


def native_api():
    class NativeTools:
        constructions = 0

        def __init__(self, agent):
            type(self).constructions += 1
            self.agent = agent
            self.grounding = agent.grounding
            self.warehouse_dictionary = object()
            self.native_state = object()

        def metadata_result(self, result, kind, locator=None):
            return {**result, "provenance": {"kind": kind, "locator": locator,
                                            "captured_at": "fixture-time"}}

        def search_semantics(self, query):
            self.agent.events.append(("native_search", query))
            self.agent.last_native_result = self.metadata_result(
                {"topics": [{"id": "native-topic", "title": "Original",
                             "native_status": "observed"}], "native_only": True},
                "semantic_library")
            return self.agent.last_native_result

        def read_topic(self, topic_id):
            self.agent.events.append(("native_read", topic_id))
            return self.metadata_result({"id": topic_id, "title": "Original"}, "semantic_library", topic_id)

        def read_semantic_mapping(self, topic_id, object_name=None, fields=None, section="overview"):
            self.agent.events.append(("native_mapping", topic_id, object_name, fields, section))
            return {"native_mapping": [topic_id, object_name, fields, section]}

        def execute_sql(self, sql, parameters=None):
            self.agent.events.append(("native_gate", sql, parameters))
            return "native-readonly-gate"

    class NativeAgent:
        def __init__(self, question, subject, execute=True, diagnostic=False, session_id=None,
                     department_id=None, on_event=None, progress=None):
            self.events = [("identity", subject, department_id), ("memory", session_id)]
            self.question = question
            self.subject = subject
            self.session_id = session_id
            self.memory = object()
            self.grounding = object()
            self.tools = NativeTools(self)
            self.original_tools = self.tools
            self.original_arguments = (question, subject, execute, diagnostic, session_id,
                                       department_id, on_event, progress)

        def invoke(self, name, *args, **kwargs):
            self.events.append(("native_invoke_audit", name))
            return getattr(self.tools, name)(*args, **kwargs)

        def complete(self):
            return "native-context-and-model-handler"

        def run(self, background_followup=False):
            self.events.extend([("workflow", background_followup), ("checkpoint",),
                                ("persist_state",), ("history",), ("delivery",), ("audit",)])
            return {"request_id": "native-request", "session_id": self.session_id,
                    "status": "partial", "answer": self.question, "executed": False}
    return NativeAgent, NativeTools


def test_provider_projects_only_business_definition_and_exact_consumption(tmp_path):
    shared, _ = provider(tmp_path)
    result = shared.search("calendar")
    topic = result["topics"][0]
    assert topic["id"] == "databoat-definition:calendar"
    assert topic["statement"] == "Periods follow calendar months."
    assert topic["technical_binding"] == {"status": "pending"}
    assert topic["physical_execution_approved"] is False and topic["business_approved"] is False
    assert topic["shared_approval"]["status"] == "approved"
    assert not any(k in json.dumps(result) for k in ("PRIVATE REVIEWER", "/private/", "physical_refs"))
    receipt = result["shared_definition_usage"]
    assert receipt["stage"] == "tool_result_prepared" and receipt["model_input_observed"] is False
    assert receipt["payload_sha256"] == fingerprint(result["topics"])
    assert receipt["entries"] == [{"entry_id": "calendar", "version": 1, "sha256": entry()["sha256"]}]
    assert shared.consumption_metadata[-1] == receipt


@pytest.mark.parametrize("changes", [
    {"status": "revoked"}, {"status": "observed"}, {"report_ids": ["another"]},
    {"scope": ["definition:other"]}, {"valid_until": "2026-01-01"},
    {"technical_binding": {"status": "verified", "physical_refs": ["dbo.Guessed.Column"]}},
    {"definition_reuse_approved": False},
    {"physical_execution_approved": True}, {"business_approved": True},
])
def test_provider_rejects_ineligible_or_physically_authorizing_records(tmp_path, changes):
    Provider, _ = api()
    path, digest = snapshot(tmp_path, entries=[entry(**changes)])
    with pytest.raises(ValueError):
        Provider(path, digest, report_context=context())


def test_provider_enforces_byte_pin_and_context_before_any_use(tmp_path):
    Provider, _ = api()
    path, digest = snapshot(tmp_path)
    with pytest.raises(ValueError, match="fingerprint|SHA|changed"):
        Provider(path, "0" * 64, report_context=context())
    with pytest.raises(ValueError, match="context"):
        Provider(path, digest, report_context=context(report_ids=["other"]))
    shared = Provider(path, digest, report_context=context())
    path.write_text(path.read_text() + " ", encoding="utf8")
    with pytest.raises(ValueError, match="fingerprint|SHA|changed"):
        shared.search("calendar")
    assert shared.consumption_metadata == []


def test_provider_rejects_conflicts_duplicate_ids_and_json_keys(tmp_path):
    Provider, _ = api()
    path, digest = snapshot(tmp_path, conflicts=[{"term": "calendar"}])
    with pytest.raises(ValueError, match="(?i)conflict"):
        Provider(path, digest, report_context=context())
    path, digest = snapshot(tmp_path, entries=[entry(), entry()])
    with pytest.raises(ValueError, match="Duplicate|duplicate"):
        Provider(path, digest, report_context=context())
    path.write_text('{"format":"one","format":"two"}', encoding="utf8")
    with pytest.raises(ValueError, match="Duplicate|duplicate"):
        Provider(path, hashlib.sha256(path.read_bytes()).hexdigest(), report_context=context())


def test_shared_topic_lookup_is_not_a_file_reader(tmp_path):
    shared, _ = provider(tmp_path)
    assert shared.read_topic("databoat-definition:calendar")["statement"].startswith("Periods")
    for topic in ("../../definitions.json", "databoat-definition:../../secret", "databoat-definition:unknown"):
        with pytest.raises(ValueError, match="Unknown|unknown|topic"):
            shared.read_topic(topic)


def test_factory_retains_original_arguments_lifecycle_and_native_objects(tmp_path):
    shared, _ = provider(tmp_path)
    _, factory = api()
    NativeAgent, NativeTools = native_api()
    AdapterAgent = factory(NativeAgent, NativeTools)
    agent = AdapterAgent("  原问题？  ", "resolved-subject", True, False, "owned-session", "real-department",
                         semantic_provider=shared)
    assert isinstance(agent, NativeAgent) and isinstance(agent.tools, NativeTools)
    assert AdapterAgent.run is NativeAgent.run and AdapterAgent.invoke is NativeAgent.invoke
    assert AdapterAgent.complete is NativeAgent.complete
    assert agent.question == "  原问题？  "
    assert agent.original_arguments[:6] == ("  原问题？  ", "resolved-subject", True, False,
                                            "owned-session", "real-department")
    assert agent.tools.native_state is agent.original_tools.native_state
    assert agent.tools.grounding is agent.grounding
    assert NativeTools.constructions == 1
    original = (agent.memory, agent.grounding, NativeAgent.run, NativeTools.search_semantics)
    result = agent.run(False)
    assert result == {"request_id": "native-request", "session_id": "owned-session",
                      "status": "partial", "answer": "  原问题？  ", "executed": False}
    assert [x[0] for x in agent.events][-6:] == ["workflow", "checkpoint", "persist_state", "history", "delivery", "audit"]
    assert original == (agent.memory, agent.grounding, NativeAgent.run, NativeTools.search_semantics)
    assert agent.invoke("execute_sql", "SELECT fixture", {"org": "fixture"}) == "native-readonly-gate"


def test_adapter_searches_native_then_shared_without_mutating_native_result(tmp_path):
    shared, _ = provider(tmp_path)
    _, factory = api()
    NativeAgent, NativeTools = native_api()
    agent = factory(NativeAgent, NativeTools)("unchanged", "subject", semantic_provider=shared)
    result = agent.invoke("search_semantics", "calendar")
    assert [x["id"] for x in result["topics"]] == ["native-topic", "databoat-definition:calendar"]
    assert result["native_only"] is True
    assert result["provenance"] == {"kind": "semantic_library", "locator": None, "captured_at": "fixture-time"}
    assert agent.last_native_result["topics"] == [{"id": "native-topic", "title": "Original", "native_status": "observed"}]
    assert agent.events[-2:] == [("native_invoke_audit", "search_semantics"), ("native_search", "calendar")]
    assert result["shared_definition_usage"]["consumer"] == "native.search_semantics"


def test_adapter_reads_original_and_shared_topics_and_only_real_native_mappings(tmp_path):
    shared, _ = provider(tmp_path)
    _, factory = api()
    NativeAgent, NativeTools = native_api()
    agent = factory(NativeAgent, NativeTools)("q", "subject", semantic_provider=shared)
    assert agent.tools.read_topic("native-topic")["id"] == "native-topic"
    result = agent.tools.read_topic("databoat-definition:calendar")
    assert result["provenance"]["kind"] == "databoat_business_definition"
    assert result["provenance"]["locator"] == "databoat-definition:calendar"
    assert result["shared_definition_usage"]["consumer"] == "native.read_topic"
    assert agent.tools.read_semantic_mapping("native-topic", "Object", ["Field"], "detail") == {
        "native_mapping": ["native-topic", "Object", ["Field"], "detail"]}
    with pytest.raises(ValueError, match="physical mapping"):
        agent.tools.read_semantic_mapping("databoat-definition:calendar")


def test_factory_keeps_instances_and_original_classes_independent(tmp_path):
    shared, _ = provider(tmp_path)
    _, factory = api()
    NativeAgent, NativeTools = native_api()
    AdapterAgent = factory(NativeAgent, NativeTools)
    first = AdapterAgent("first", "one", semantic_provider=shared)
    ordinary = NativeAgent("ordinary", "two")
    assert type(ordinary.tools) is NativeTools
    assert ordinary.tools.search_semantics("calendar")["topics"][0]["id"] == "native-topic"
    assert first.question == "first" and ordinary.question == "ordinary"
    with pytest.raises(TypeError):
        AdapterAgent("untrusted", "subject", semantic_provider={"path": "message supplied"})


def test_adapter_rejects_native_namespace_collision(tmp_path):
    shared, _ = provider(tmp_path)
    _, factory = api()
    NativeAgent, NativeTools = native_api()
    class CollisionTools(NativeTools):
        def search_semantics(self, query):
            return {"topics": [{"id": "databoat-definition:calendar"}]}
    class CollisionAgent(NativeAgent):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.tools = CollisionTools(self)
    agent = factory(CollisionAgent, CollisionTools)("q", "subject", semantic_provider=shared)
    with pytest.raises(ValueError, match="namespace|collision"):
        agent.tools.search_semantics("calendar")


def test_provider_rejects_unmatched_context_terms_and_private_scope(tmp_path):
    Provider, _ = api()
    path, digest = snapshot(tmp_path, entries=[entry(term="unrelated", aliases=[])])
    with pytest.raises(ValueError, match="context|term"):
        Provider(path, digest, report_context=context())
    private_context = context(scope=["/private/definition-scope"])
    path, digest = snapshot(tmp_path, entries=[entry(scope=private_context["scope"])],
                            report_context=private_context)
    with pytest.raises(ValueError, match="Private|private"):
        Provider(path, digest, report_context=private_context)


def test_native_provenance_collision_does_not_record_shared_consumption(tmp_path):
    shared, _ = provider(tmp_path)
    _, factory = api()
    NativeAgent, NativeTools = native_api()
    class CollisionTools(NativeTools):
        def search_semantics(self, query):
            return {"topics": [], "shared_definition_usage": {"untrusted": True}}
    class CollisionAgent(NativeAgent):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.tools = CollisionTools(self)
    agent = factory(CollisionAgent, CollisionTools)("q", "subject", semantic_provider=shared)
    with pytest.raises(ValueError, match="collision"):
        agent.tools.search_semantics("calendar")
    assert shared.consumption_metadata == []


def test_complete_projected_business_conditions_reach_search_and_topic(tmp_path):
    content = {"statement": "Periods follow calendar months.",
               "conditions": {"statement": "Only finalized invoices."},
               "grain": "invoice", "time_basis": "invoice date",
               "null_policy": "Exclude unknown dates."}
    shared, _ = provider(tmp_path, entries=[entry(content=content)])
    assert shared.search("calendar")["topics"][0]["content"] == content
    assert shared.read_topic("databoat-definition:calendar")["content"] == content


def test_current_guard_blocks_stale_snapshot_before_native_search(tmp_path):
    Provider, factory = api()
    path, digest = snapshot(tmp_path)
    active = [True]
    def current_guard():
        if not active[0]:
            raise ValueError("Definition withdrawn")
    shared = Provider(path, digest, report_context=context(), current_guard=current_guard)
    NativeAgent, NativeTools = native_api()
    agent = factory(NativeAgent, NativeTools)("q", "subject", semantic_provider=shared)
    active[0] = False
    before = list(agent.events)
    with pytest.raises(ValueError, match="withdrawn"):
        agent.tools.search_semantics("calendar")
    assert agent.events == before and shared.consumption_metadata == []
    with pytest.raises(ValueError, match="withdrawn"):
        shared.read_topic("databoat-definition:calendar")
    with pytest.raises(TypeError):
        Provider(path, digest, report_context=context(), current_guard={"untrusted": True})


def test_namespace_guard_covers_construction_direct_reads_and_mappings(tmp_path):
    shared, _ = provider(tmp_path)
    _, factory = api()
    NativeAgent, NativeTools = native_api()
    native_ids = ["native-topic"]
    def namespace_guard():
        if any(x.startswith("databoat-definition:") for x in native_ids):
            raise ValueError("Native namespace collision")
    AdapterAgent = factory(NativeAgent, NativeTools, namespace_guard=namespace_guard)
    agent = AdapterAgent("q", "subject", semantic_provider=shared)
    native_ids.append("databoat-definition:calendar")
    for action in (lambda: agent.tools.read_topic("databoat-definition:calendar"),
                   lambda: agent.tools.read_semantic_mapping("databoat-definition:calendar"),
                   lambda: agent.tools.search_semantics("calendar")):
        with pytest.raises(ValueError, match="namespace collision"):
            action()
    with pytest.raises(ValueError, match="namespace collision"):
        AdapterAgent("q", "subject", semantic_provider=shared)
    assert shared.consumption_metadata == []
