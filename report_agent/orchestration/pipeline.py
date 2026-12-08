"""Production architecture A: fixed artifact-driven stage pipeline."""

from dataclasses import dataclass
from typing import Any, Protocol

from report_agent.agents.base import DeterministicHardFailure, RetryableGenerationError


class UsageSink(Protocol):
    def record_usage(self, **kwargs: Any) -> bool: ...


@dataclass(frozen=True)
class PipelineResult:
    state: str
    artifact: Any = None
    error: str = ""
    state_history: tuple[str, ...] = ()


class PipelineA:
    stages = ("requirement", "planner", "worker", "reviewer")

    def __init__(self, requirement, planner, worker, reviewer, usage_sink: UsageSink, max_worker_attempts: int = 2):
        self.agents = (requirement, planner, worker, reviewer)
        self.usage_sink = usage_sink
        self.max_worker_attempts = max_worker_attempts

    def _transition(self, run_id: str, history: list[str], state: str) -> None:
        history.append(state)
        append_event = getattr(self.usage_sink, "append_event", None)
        if append_event is not None:
            append_event(run_id, "pipeline_state_changed", {"state": state})

    def _record(self, run_id: str, stage: str, attempt: int, usage) -> None:
        self.usage_sink.record_usage(run_id=run_id, stage=stage, attempt=attempt,
                                     input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                                     model=usage.model)

    def run(self, run_id: str, request_text: str) -> PipelineResult:
        value: Any = request_text
        history: list[str] = []
        self._transition(run_id, history, "received")
        success_states = ("specified", "planned", "candidate_ready", "reviewed")
        try:
            for stage, agent, success_state in zip(self.stages, self.agents, success_states):
                attempts = self.max_worker_attempts if stage == "worker" else 1
                for attempt in range(1, attempts + 1):
                    try:
                        result = agent.run(value)
                        self._record(run_id, stage, attempt, result.usage)
                        value = result.artifact
                        self._transition(run_id, history, success_state)
                        break
                    except RetryableGenerationError:
                        if attempt == attempts: raise
            self._transition(run_id, history, "awaiting_human")
            return PipelineResult("awaiting_human", value, state_history=tuple(history))
        except DeterministicHardFailure as exc:
            self._transition(run_id, history, "blocked")
            return PipelineResult("blocked", value, str(exc), tuple(history))
        except RetryableGenerationError as exc:
            self._transition(run_id, history, "blocked")
            return PipelineResult("blocked", value, str(exc), tuple(history))
