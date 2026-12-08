from types import SimpleNamespace
import pytest
from report_agent.agents.token_budget import TokenBudgetClient
from report_agent.agents.base import DeterministicHardFailure, RetryableGenerationError

class Client:
    config = None
    calls = 0
    def invoke(self, *args, **kwargs):
        self.calls += 1
        return SimpleNamespace(usage=SimpleNamespace(total_tokens=7))

def test_shared_roles_and_one_call_overshoot():
    c=Client(); b=TokenBudgetClient(c,10)
    b.invoke('requirement');b.invoke('planner')
    assert b.used == 14
    with pytest.raises(DeterministicHardFailure):b.invoke('worker')
    assert c.calls == 2

def test_unknown_failure_stops_subsequent_paid_calls():
    class Broken(Client):
        def invoke(self,*args,**kwargs):
            self.calls+=1
            raise RetryableGenerationError('unknown usage')
    c=Broken();b=TokenBudgetClient(c,10)
    with pytest.raises(RetryableGenerationError):b.invoke()
    with pytest.raises(DeterministicHardFailure):b.invoke()
    assert c.calls==1

@pytest.mark.parametrize('value',[True,0,-1,None,1.5])
def test_invalid_limit(value):
    with pytest.raises(ValueError):TokenBudgetClient(Client(),value)

def test_retry_wrapper_preserves_known_zero_call_budget_rejection():
    from report_agent.agents.codex_stage import RetryingStageAgent
    client = Client()
    budget = TokenBudgetClient(client, 7)
    budget.invoke()

    class Stage:
        def run(self, value):
            budget.invoke()

    with pytest.raises(DeterministicHardFailure) as caught:
        RetryingStageAgent(Stage(), retry_budget=1).run(None)
    assert client.calls == 1
    assert caught.value.usage_complete is True
    assert caught.value.usages == ()

def test_retry_wrapper_keeps_previous_unknown_usage_on_budget_rejection():
    from report_agent.agents.codex_stage import RetryingStageAgent

    class Broken(Client):
        def invoke(self, *args, **kwargs):
            self.calls += 1
            raise RetryableGenerationError('unknown usage')

    client = Broken()
    budget = TokenBudgetClient(client, 10)

    class Stage:
        def run(self, value):
            budget.invoke()

    with pytest.raises(DeterministicHardFailure) as caught:
        RetryingStageAgent(Stage(), retry_budget=1).run(None)
    assert client.calls == 1
    assert caught.value.usage_complete is False

def test_retry_wrapper_keeps_unmetered_hard_failure_unknown():
    from report_agent.agents.codex_stage import RetryingStageAgent

    class Stage:
        def run(self, value):
            raise DeterministicHardFailure('runtime failed without usage')

    with pytest.raises(DeterministicHardFailure) as caught:
        RetryingStageAgent(Stage(), retry_budget=1).run(None)
    assert caught.value.usage_complete is False
