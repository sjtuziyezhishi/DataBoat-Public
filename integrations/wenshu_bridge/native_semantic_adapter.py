"""Explicit instance-level native tool composition; never imports or patches wenshu."""
from copy import deepcopy

from .semantic_provider import BusinessDefinitionProvider, PREFIX


def make_adapter_agent_class(native_agent_class, native_tools_class, *, namespace_guard=None):
    """Keep native identity, run/invoke/context/audit/SQL methods inherited.

    Classes are supplied by the administrator-controlled worker after backend
    import and source verification. No path or factory is accepted from a chat.
    Native Tools state is transferred once, avoiding a second dictionary init.
    """
    if not isinstance(native_agent_class, type) or not isinstance(native_tools_class, type):
        raise TypeError("Explicit native Agent and Tools classes required")
    if namespace_guard is not None and not callable(namespace_guard):
        raise TypeError("Trusted native namespace guard must be callable")

    def verify_namespace():
        if namespace_guard is not None and namespace_guard() is False:
            raise ValueError("Native namespace guard rejected the shared prefix")
    for cls, methods in ((native_agent_class, ("run", "invoke")),
                         (native_tools_class, ("metadata_result", "search_semantics", "read_topic",
                                               "read_semantic_mapping"))):
        if any(not callable(getattr(cls, name, None)) for name in methods):
            raise TypeError("Unsupported native semantic API")

    class AdapterTools(native_tools_class):
        def __init__(self, existing, semantic_provider):
            if not isinstance(existing, native_tools_class) or not hasattr(existing, "__dict__"):
                raise TypeError("Existing initialized native Tools state required")
            self.__dict__.update(existing.__dict__)
            self._databoat_semantic_provider = semantic_provider

        def search_semantics(self, query):
            self._databoat_semantic_provider.verify_snapshot()
            verify_namespace()
            original = super().search_semantics(query)
            if not isinstance(original, dict) or not isinstance(original.get("topics"), list):
                raise ValueError("Native semantic search response shape changed")
            if any(not isinstance(x, dict) or not isinstance(x.get("id"), str) for x in original["topics"]):
                raise ValueError("Native semantic topic shape changed")
            if any(x["id"].startswith(PREFIX) for x in original["topics"]):
                raise ValueError("Native semantic namespace collision")
            if "shared_definition_usage" in original:
                raise ValueError("Native semantic provenance namespace collision")
            shared = self._databoat_semantic_provider.search(query)
            result = deepcopy(original)
            result["topics"].extend(shared["topics"])
            result["shared_definition_usage"] = shared["shared_definition_usage"]
            return result

        def read_topic(self, topic_id):
            if isinstance(topic_id, str) and topic_id.startswith(PREFIX):
                verify_namespace()
                result = self._databoat_semantic_provider.read_topic(topic_id)
                return self.metadata_result(result, "databoat_business_definition", topic_id)
            return super().read_topic(topic_id)

        def read_semantic_mapping(self, topic_id, object_name=None, fields=None, section="overview"):
            if isinstance(topic_id, str) and topic_id.startswith(PREFIX):
                verify_namespace()
                raise ValueError("Shared business definition has no verified native physical mapping")
            return super().read_semantic_mapping(topic_id, object_name, fields, section)

    class AdapterAgent(native_agent_class):
        def __init__(self, *args, semantic_provider, **kwargs):
            if not isinstance(semantic_provider, BusinessDefinitionProvider):
                raise TypeError("Trusted pinned business definition provider required")
            # Recheck the pinned export before native identity/memory initialization.
            semantic_provider.verify_snapshot()
            verify_namespace()
            super().__init__(*args, **kwargs)
            self.tools = AdapterTools(self.tools, semantic_provider)

    return AdapterAgent
