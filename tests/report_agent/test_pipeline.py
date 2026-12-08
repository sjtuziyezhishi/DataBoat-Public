import unittest

from report_agent.agents.base import AgentResult, DeterministicHardFailure
from report_agent.domain.artifacts import ModelUsage, QueryPlan, ReportSpec, ReviewEvidence, SQLCandidate
from report_agent.orchestration.pipeline import PipelineA


class UsageSink:
    def __init__(self): self.calls = []; self.events = []
    def record_usage(self, **kwargs): self.calls.append(kwargs); return True
    def append_event(self, run_id, event_type, payload): self.events.append((run_id, event_type, payload))


class ScriptedAgent:
    def __init__(self, name, artifact, order, fail=False):
        self.name, self.artifact, self.order, self.fail = name, artifact, order, fail
        self.received = []
    def run(self, value):
        self.order.append(self.name); self.received.append(value)
        if self.fail: raise DeterministicHardFailure("unsafe SQL")
        return AgentResult(self.artifact, ModelUsage(self.name, 2, 1))


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.order = []; self.usage = UsageSink()
        self.spec = ReportSpec("r1", "migration", "U9", "monthly inventory")
        self.plan = QueryPlan("r1", ("draft",))
        self.candidate = SQLCandidate("r1", "SELECT id FROM inventory LIMIT 10")
        self.evidence = ReviewEvidence("r1", "pass", ("safety",))

    def test_fixed_order_structured_handoffs_and_usage(self):
        agents = [
            ScriptedAgent("requirement", self.spec, self.order), ScriptedAgent("planner", self.plan, self.order),
            ScriptedAgent("worker", self.candidate, self.order), ScriptedAgent("reviewer", self.evidence, self.order),
        ]
        result = PipelineA(*agents, usage_sink=self.usage).run("run-1", "raw user chat")
        self.assertEqual(self.order, ["requirement", "planner", "worker", "reviewer"])
        self.assertIs(agents[1].received[0], self.spec); self.assertIs(agents[2].received[0], self.plan)
        self.assertIs(agents[3].received[0], self.candidate)
        self.assertEqual(result.state, "awaiting_human")
        self.assertEqual(
            result.state_history,
            ("received", "specified", "planned", "candidate_ready", "reviewed", "awaiting_human"),
        )
        self.assertEqual(
            [event[2]["state"] for event in self.usage.events],
            list(result.state_history),
        )
        self.assertEqual(len(self.usage.calls), 4)

    def test_hard_failure_stops_pipeline(self):
        agents = [
            ScriptedAgent("requirement", self.spec, self.order), ScriptedAgent("planner", self.plan, self.order),
            ScriptedAgent("worker", self.candidate, self.order, fail=True), ScriptedAgent("reviewer", self.evidence, self.order),
        ]
        result = PipelineA(*agents, usage_sink=self.usage).run("run-1", "request")
        self.assertEqual(result.state, "blocked")
        self.assertEqual(result.state_history, ("received", "specified", "planned", "blocked"))
        self.assertEqual(self.order, ["requirement", "planner", "worker"])


if __name__ == "__main__": unittest.main()
