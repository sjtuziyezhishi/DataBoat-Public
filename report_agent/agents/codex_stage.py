"""Stage-agent implementation backed by a structured Codex runtime."""

from __future__ import annotations

from dataclasses import asdict, dataclass, is_dataclass
from enum import Enum
from typing import Any, Mapping
from copy import deepcopy

from report_agent.agents.base import (
    AgentResult,
    DeterministicHardFailure,
    RetryableGenerationError,
)
from report_agent.domain.artifacts import ModelUsage
from report_agent.agents.codecs import ArtifactCodec
from report_agent.agents.codex_exec import CodexExecClient
from report_agent.skills import skill_context
from report_agent.evidence.generation_gaps import GenerationEvidenceGap, generation_gap
from report_agent.agents.generation_contract import CONTRACT_GUIDANCE, generation_contract, record_attempt


@dataclass(frozen=True)
class RepairInput:
    """Public feedback for a bounded correction of a rejected artifact."""

    original_input: Any
    rejected_artifact: Any
    validation_error: str
    attempt_number: int
    remaining_repairs: int


def json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Enum):
        return value.value
    if hasattr(value, "to_dict"):
        return json_safe(value.to_dict())
    if is_dataclass(value):
        return json_safe(asdict(value))
    if isinstance(value, Mapping):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [json_safe(item) for item in value]
    raise TypeError(f"unsupported stage input type: {type(value).__name__}")


class CodexStageAgent:
    def __init__(
        self,
        stage: str,
        instructions: str,
        codec: ArtifactCodec,
        client: CodexExecClient,
        *,
        context: Mapping[str, Any] | None = None,
        output_validator=None,
        output_normalizer=None,
        validation_feedback: bool = True,
    ):
        self.stage = stage
        self.instructions = instructions + '\n\n' + CONTRACT_GUIDANCE
        self.codec = codec
        self.client = client
        from report_agent.agents.static_context import isolate_static_module_context, STATIC_MODULE_GUIDANCE
        self.context = isolate_static_module_context(stage, context)
        if ('static_module_evidence' in self.context or
                'static_module_evidence' in self.context.get('evidence', {})):
            self.instructions += '\n\n' + STATIC_MODULE_GUIDANCE
        feedback_file=self.context.pop('feedback_resolution_file',None)
        if feedback_file and stage in {'data_expert','planner','worker','monolithic','requirement'}:
            from report_agent.review.feedback_workset import load_guides
            loaded=load_guides(feedback_file)
            if any(g['report_id']!=self.context.get('report_id') for g in loaded):
                raise ValueError('Feedback workset does not match the agent report')
            self.context['human_guides']=[*self.context.get('human_guides',[]),*loaded]
        experience = skill_context(stage, self.context)
        self.context.pop('human_guides', None)
        if experience:
            self.context['experience'] = experience
        else:
            self.context.pop('experience', None)
        self.context['generation_contract'] = generation_contract(self.context)
        self.output_validator = output_validator
        self.output_normalizer = output_normalizer
        self.validation_feedback = validation_feedback
        self.semantic_delivery = []

    def run(self, value: Any) -> AgentResult:
        payload = {"input": json_safe(value), "context": json_safe(self.context)}
        invocation_payload=deepcopy(payload)
        runtime_result = self.client.invoke(
            self.stage, self.instructions, payload, self.codec.schema
        )
        from pathlib import Path
        from core.semantics.delivery import delivery_event
        audit=getattr(getattr(self.client,'config',None),'audit_directory',None)
        try:
            event=delivery_event(consumer='report_migration',stage=self.stage,outcome='invoke_returned',
                payload=invocation_payload,input_sha256=None,output=runtime_result.data,
                instructions=self.instructions,schema=self.codec.schema,
                directory=Path(audit)/'semantic-delivery' if audit is not None else None)
        except OSError as exc:
            raise DeterministicHardFailure('Semantic delivery receipt could not be saved',usage=runtime_result.usage) from exc
        if event is not None:self.semantic_delivery.append(event)
        try:
            artifact = self.codec.decode(runtime_result.data)
        except (KeyError, TypeError, ValueError) as exc:
            record_attempt(self.client, self.stage, runtime_result, 'decode_rejected', str(exc))
            if self.validation_feedback and self.stage in {'monolithic','worker'} and generation_gap(output=runtime_result.data)['conditions']:
                raise GenerationEvidenceGap(artifact=runtime_result.data, usage=runtime_result.usage, validation_error=str(exc)) from exc
            raise RetryableGenerationError(
                f"invalid {self.stage} output: {exc}", usage=runtime_result.usage,
                artifact=runtime_result.data if self.validation_feedback else None,
                validation_error=str(exc) if self.validation_feedback else '',
            ) from exc
        expected_report_id = self.context.get("report_id")
        identity_artifact = artifact.report_spec if hasattr(artifact, "report_spec") else artifact
        actual_report_id = getattr(identity_artifact, "report_id", None)
        if expected_report_id and actual_report_id and actual_report_id != expected_report_id:
            record_attempt(self.client, self.stage, runtime_result, 'identity_rejected', 'report identity drift')
            raise DeterministicHardFailure(
                f"invalid {self.stage} output: report identity drift", usage=runtime_result.usage
            )
        if isinstance(artifact, type(None)):
            record_attempt(self.client, self.stage, runtime_result, 'identity_rejected', 'null artifact')
            raise DeterministicHardFailure(f"invalid {self.stage} output", usage=runtime_result.usage)
        for field in ("source_mode", "target_system"):
            expected = self.context.get(field)
            actual = getattr(identity_artifact, field, None)
            if expected and actual and actual != expected:
                record_attempt(self.client, self.stage, runtime_result, 'identity_rejected', f'context drift for {field}')
                raise DeterministicHardFailure(
                    f"invalid {self.stage} output: context drift for {field}",
                    usage=runtime_result.usage,
                )
        if self.output_validator is not None or self.output_normalizer is not None:
            try:
                if self.output_normalizer is not None:
                    normalized = self.output_normalizer(artifact, value)
                    if normalized != artifact:
                        _record_normalization(self.client, self.stage, artifact, normalized, self.context)
                        artifact = normalized
                if self.output_validator is not None:
                    self.output_validator(artifact, value)
            except (TypeError, ValueError) as exc:
                record_attempt(self.client, self.stage, runtime_result, 'validation_rejected', str(exc))
                if self.validation_feedback and self.stage in {'monolithic','worker'} and generation_gap(output=runtime_result.data)['conditions']:
                    raise GenerationEvidenceGap(artifact=artifact, raw_artifact=runtime_result.data, usage=runtime_result.usage, validation_error=str(exc)) from exc
                raise RetryableGenerationError(
                    f"invalid {self.stage} output: validation failed ({exc})",
                    usage=runtime_result.usage,
                    artifact=artifact if self.validation_feedback else None,
                    validation_error=str(exc) if self.validation_feedback else "",
                ) from exc
        record_attempt(self.client, self.stage, runtime_result, 'accepted')
        return AgentResult(artifact, runtime_result.usage)


def _record_normalization(client, stage, raw, normalized, context):
    """Private deterministic transformation audit, separate from raw model output."""
    import hashlib, json
    from pathlib import Path
    from uuid import uuid4
    directory = getattr(getattr(client, 'config', None), 'audit_directory', None)
    if directory is None:
        return
    encode = lambda value: json.dumps(json_safe(value), ensure_ascii=False, sort_keys=True)
    packet = {'origin': 'framework-syntax-normalization', 'stage': stage,
              'raw_artifact': json_safe(raw), 'normalized_artifact': json_safe(normalized),
              'raw_sha256': hashlib.sha256(encode(raw).encode()).hexdigest(),
              'normalized_sha256': hashlib.sha256(encode(normalized).encode()).hexdigest(),
              'evidence_sha256': hashlib.sha256(encode(context.get('evidence', {})).encode()).hexdigest(),
              'business_approved': False}
    directory = Path(directory)/'normalizations'; directory.mkdir(parents=True, exist_ok=True)
    with (directory/(uuid4().hex+'.json')).open('x', encoding='utf8') as f:
        json.dump(packet, f, ensure_ascii=False, indent=2)


class RetryingStageAgent:
    """Apply one frozen retry budget while retaining failed-attempt token usage."""

    def __init__(self, agent, retry_budget: int):
        if retry_budget < 0:
            raise ValueError("retry_budget must be non-negative")
        self.agent = agent
        self.retry_budget = retry_budget

    def run(self, value: Any) -> AgentResult:
        usages = []
        usage_complete = True
        last_error = None
        original_value = value
        current_value = value
        validation_errors = []
        rejected_artifacts = []
        for attempt in range(1, self.retry_budget + 2):
            try:
                result = self.agent.run(current_value)
                usages.append(result.usage)
                usage = ModelUsage(
                    result.usage.stage,
                    sum(item.input_tokens for item in usages),
                    sum(item.output_tokens for item in usages),
                    result.usage.model,
                )
                return AgentResult(
                    result.artifact, usage, attempt,
                    usage_complete and result.usage_complete,
                    tuple(validation_errors) + result.validation_errors,
                    tuple(rejected_artifacts) + result.rejected_artifacts,
                )
            except DeterministicHardFailure as exc:
                if exc.usage is not None:
                    usages.append(exc.usage)
                elif not (exc.attempts == 0 and exc.usage_complete is True):
                    usage_complete = False
                exc.attempts = attempt
                exc.retries = attempt - 1
                exc.usage_complete = usage_complete
                exc.usages = tuple(usages)
                if usages:
                    exc.usage = ModelUsage(usages[-1].stage,
                        sum(u.input_tokens for u in usages),
                        sum(u.output_tokens for u in usages), usages[-1].model)
                exc.validation_errors = tuple(validation_errors)
                exc.last_rejected_artifact = rejected_artifacts[-1] if rejected_artifacts else None
                raise
            except RetryableGenerationError as exc:
                last_error = exc
                if exc.usage is not None:
                    usages.append(exc.usage)
                else:
                    usage_complete = False
                if exc.validation_error:
                    validation_errors.append(exc.validation_error)
                if exc.artifact is not None:
                    rejected_artifacts.append(exc.artifact)
                if attempt > self.retry_budget:
                    exc.attempts = attempt
                    exc.retries = attempt - 1
                    exc.usage_complete = usage_complete
                    if usages:
                        exc.usage = ModelUsage(
                            usages[-1].stage,
                            sum(item.input_tokens for item in usages),
                            sum(item.output_tokens for item in usages),
                            usages[-1].model,
                        )
                        exc.usages = (exc.usage,)
                    exc.validation_errors = tuple(validation_errors)
                    exc.last_rejected_artifact = (
                        rejected_artifacts[-1] if rejected_artifacts else None
                    )
                    raise
                if exc.artifact is not None and exc.validation_error:
                    current_value = RepairInput(
                        original_input=original_value,
                        rejected_artifact=exc.artifact,
                        validation_error=exc.validation_error,
                        attempt_number=attempt + 1,
                        remaining_repairs=self.retry_budget - attempt,
                    )
                else:
                    current_value = original_value
        raise last_error  # pragma: no cover
