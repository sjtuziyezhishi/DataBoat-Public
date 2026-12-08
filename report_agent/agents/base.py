from dataclasses import dataclass
from typing import Any, Generic, Protocol, TypeVar

from report_agent.domain.artifacts import ModelUsage

InputT = TypeVar("InputT"); OutputT = TypeVar("OutputT")


class GenerationError(RuntimeError):
    def __init__(self, message: str, *, usage=None):
        super().__init__(message)
        self.usage = usage
        self.usages = (usage,) if usage is not None else ()
        self.attempts = 1
        self.retries = 0
        self.usage_complete = usage is not None


class DeterministicHardFailure(GenerationError): pass
class RetryableGenerationError(GenerationError):
    def __init__(
        self,
        message: str,
        *,
        usage=None,
        artifact=None,
        validation_error: str = "",
    ):
        super().__init__(message, usage=usage)
        self.artifact = artifact
        self.validation_error = validation_error
        self.validation_errors = (validation_error,) if validation_error else ()
        self.last_rejected_artifact = artifact


@dataclass(frozen=True)
class AgentResult(Generic[OutputT]):
    artifact: OutputT
    usage: ModelUsage
    attempts: int = 1
    usage_complete: bool = True
    validation_errors: tuple[str, ...] = ()
    rejected_artifacts: tuple[Any, ...] = ()


class StageAgent(Protocol[InputT, OutputT]):
    def run(self, value: InputT) -> AgentResult[OutputT]: ...
