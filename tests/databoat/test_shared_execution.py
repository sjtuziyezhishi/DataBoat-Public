import pytest

def test_legacy_and_core_use_one_execution_module():
    import core.execution.queries as core
    import report_agent.requirements.execution as legacy
    assert legacy is core
    assert core.prepare_query.__module__ == 'core.execution.queries'

def test_registered_namespace_policy_is_owned_by_core():
    import core.execution.namespaces as core
    import report_agent.execution.registered_namespaces as legacy
    assert legacy is core
