"""Structured, read-only adapter for the official ``codex exec`` runtime."""

from __future__ import annotations

import json
import hashlib
import re
import os
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence

from report_agent.agents.base import DeterministicHardFailure, RetryableGenerationError
from report_agent.agents.owned_process import run_owned_process, ProcessOwnershipError
from report_agent.agents.codex_audit import record_invocation
from report_agent.agents.codex_events import parse_codex_events
from report_agent.domain.artifacts import ModelUsage
from report_agent.domain.validation import require_text

_ENV_ALLOWLIST = frozenset({
    "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
    "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "LANG", "LC_ALL",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
})


def sanitized_failure_diagnostic(stdout: str, stderr: str) -> dict:
    """Preserve only fixed error labels and a fingerprint, never CLI payloads.

    A matched label describes text emitted by the CLI, not a verified root cause.
    Unknown failures deliberately remain unknown.
    """
    combined = stdout + '\n' + stderr
    labels = (
        ('input_limit', ('input_too_large', 'input exceeds the maximum length')),
        ('context_limit', ('context_length_exceeded', 'maximum context length')),
        ('rate_limit', ('rate_limit_exceeded', 'rate limit reached')),
        ('authentication', ('invalid_api_key', 'authentication_error')),
        ('network', ('connection reset by peer', 'connection refused', 'dns resolution failed')),
    )
    text = combined.casefold()
    category = next((label for label, phrases in labels if any(
        re.search(r'(?<!\w)' + re.escape(phrase) + r'(?!\w)', text)
        for phrase in phrases)), 'unknown')
    return {'category': category, 'diagnostic_sha256': hashlib.sha256(
        combined.encode('utf-8')).hexdigest(), 'stderr_utf8_bytes': len(stderr.encode('utf-8'))}


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


class CommandRunner(Protocol):
    def run(
        self,
        argv: Sequence[str],
        *,
        input_text: str,
        cwd: Path,
        env: Mapping[str, str],
        timeout_seconds: int,
    ) -> CommandResult: ...


class SubprocessCommandRunner:
    """Run Codex without a shell so model-controlled text cannot alter argv."""

    def run(
        self,
        argv: Sequence[str],
        *,
        input_text: str,
        cwd: Path,
        env: Mapping[str, str],
        timeout_seconds: int,
    ) -> CommandResult:
        completed = run_owned_process(
            list(argv),
            input=input_text,
            cwd=str(cwd),
            env=dict(env),
            timeout=timeout_seconds,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        return CommandResult(completed.returncode, completed.stdout, completed.stderr)


@dataclass(frozen=True)
class CodexExecConfig:
    workspace: Path
    codex_home: Path
    executable: str = "codex"
    model: str = ""
    profile: str = ""
    sandbox: str = "read-only"
    reasoning_effort: str = "low"
    ignore_user_config: bool = True
    skip_git_repo_check: bool = True
    timeout_seconds: int = 300
    audit_directory: Path | None = None
    isolate_review_filesystem: bool = False
    review_native_executable: Path | None = None
    filesystem_isolation_backend: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "workspace", Path(self.workspace).resolve())
        object.__setattr__(self, "codex_home", Path(self.codex_home).resolve())
        require_text(self.executable, "executable")
        if self.sandbox != "read-only":
            raise ValueError("Codex report agents must use the read-only sandbox")
        if self.reasoning_effort not in {"low", "medium", "high"}:
            raise ValueError("reasoning_effort must be low, medium, or high")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if not self.workspace.is_dir():
            raise ValueError("workspace must be an existing directory")
        if type(self.isolate_review_filesystem) is not bool:
            raise ValueError("review isolation must be boolean")
        if self.filesystem_isolation_backend not in {None,'bubblewrap','chroot'}:
            raise ValueError('Explicit supported filesystem isolation backend required')
        if self.filesystem_isolation_backend and not self.isolate_review_filesystem:
            raise ValueError('Filesystem isolation backend requires isolation')
        if self.isolate_review_filesystem and (not self.ignore_user_config or self.profile):
            raise ValueError("isolated reviewer cannot load user config or profiles")


@dataclass(frozen=True)
class CodexRuntimeResult:
    data: dict[str, Any]
    usage: ModelUsage
    thread_id: str = ""
    cached_input_tokens: int | None = None


class CodexExecClient:
    """Invoke one bounded Codex turn and return only its schema-bound result."""

    def __init__(self, config: CodexExecConfig, runner: CommandRunner | None = None):
        self.config = config
        self.runner = runner or SubprocessCommandRunner()

    def invoke(
        self,
        stage: str,
        instructions: str,
        payload: Mapping[str, Any],
        output_schema: Mapping[str, Any],
    ) -> CodexRuntimeResult:
        require_text(stage, "stage")
        require_text(instructions, "instructions")
        prompt = self._build_prompt(instructions, payload)
        started = time.perf_counter()
        result = failure = None
        try:
            result = self._invoke(stage, prompt, output_schema)
            return result
        except Exception as exc:
            failure = exc
            raise
        finally:
            try:
                record_invocation(
                    self.config.audit_directory, stage=stage, model=self.config.model,
                    prompt=prompt, elapsed_seconds=time.perf_counter() - started,
                    result=result, failure=failure,
                )
            except OSError as exc:
                # Never retry a successful paid call solely because its receipt failed.
                # A failed invocation retains its original exception and usage.
                if failure is None:
                    raise DeterministicHardFailure(
                        "Codex invocation metadata could not be saved",
                        usage=result.usage if result is not None else None,
                    ) from exc

    def _invoke(self, stage: str, prompt: str,
                output_schema: Mapping[str, Any]) -> CodexRuntimeResult:
        with tempfile.TemporaryDirectory(prefix="evoquery-codex-") as temp_dir:
            temp_path = Path(temp_dir)
            schema_path = temp_path / "output.schema.json"
            output_path = temp_path / "last-message.json"
            if self.config.isolate_review_filesystem:
                output_path = temp_path / "review-output" / "last-message.json"
            schema_path.write_text(
                json.dumps(output_schema, ensure_ascii=False, sort_keys=True), encoding="utf-8"
            )
            argv = self._argv(schema_path, output_path)
            env = {key: value for key, value in os.environ.items() if key.upper() in _ENV_ALLOWLIST}
            env["CODEX_HOME"] = str(self.config.codex_home)
            try:
                run = self.runner.run
                if self.config.isolate_review_filesystem:
                    from report_agent.review.runtime_isolation import run_isolated
                    from functools import partial
                    env["EVOQUERY_REVIEW_ISOLATION_BACKEND"] = self.config.filesystem_isolation_backend or os.environ.get(
                        "EVOQUERY_REVIEW_ISOLATION_BACKEND", "bubblewrap")
                    native = self.config.review_native_executable or os.environ.get("EVOQUERY_REVIEW_CODEX_BINARY")
                    if not native:
                        raise OSError("configure a native Codex executable for isolated review")
                    run = partial(run_isolated, self.runner, binary=native,
                                  auth_file=self.config.codex_home / "auth.json")
                completed = run(
                    argv,
                    input_text=prompt,
                    cwd=self.config.workspace,
                    env=env,
                    timeout_seconds=self.config.timeout_seconds,
                )
            except subprocess.TimeoutExpired as exc:
                partial = exc.stdout or exc.output or ""
                if isinstance(partial, bytes):
                    partial = partial.decode("utf-8", errors="replace")
                in_tokens, out_tokens, _, known = self._parse_events(partial)
                timeout_usage = (
                    ModelUsage(stage, in_tokens, out_tokens, self.config.model or "codex")
                    if known else None
                )
                raise RetryableGenerationError(
                    f"Codex stage {stage} timed out after {self.config.timeout_seconds}s",
                    usage=timeout_usage,
                ) from exc
            except ProcessOwnershipError as exc:
                raise DeterministicHardFailure(
                    'Codex invocation process ownership or cleanup could not be verified') from exc
            except FileNotFoundError as exc:
                raise DeterministicHardFailure("Codex executable was not found") from exc
            except OSError as exc:
                raise DeterministicHardFailure("Codex process could not be started") from exc

            events = parse_codex_events(completed.stdout)
            input_tokens, output_tokens = events.input_tokens, events.output_tokens
            thread_id, usage_known = events.thread_id, events.usage_known
            failure_usage = (
                ModelUsage(stage, input_tokens, output_tokens, self.config.model or "codex")
                if usage_known else None
            )
            if completed.returncode != 0:
                diagnostic = sanitized_failure_diagnostic(completed.stdout, completed.stderr)
                failure = RetryableGenerationError(
                    f"Codex stage {stage} failed with exit code {completed.returncode}"
                    f" (diagnostic category: {diagnostic['category']})",
                    usage=failure_usage,
                )
                failure.runtime_diagnostic = diagnostic
                raise failure
            if not output_path.is_file():
                raise DeterministicHardFailure(
                    "Codex did not produce a structured final response", usage=failure_usage
                )
            try:
                data = json.loads(output_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise DeterministicHardFailure(
                    "Codex final response is not valid JSON", usage=failure_usage
                ) from exc
            if not isinstance(data, dict):
                raise DeterministicHardFailure(
                    "Codex final response must be a JSON object", usage=failure_usage
                )

            if not usage_known:
                raise DeterministicHardFailure("Codex usage was missing from JSONL events")
            usage = ModelUsage(stage, input_tokens, output_tokens, self.config.model or "codex")
            return CodexRuntimeResult(data, usage, thread_id, events.cached_input_tokens)

    def _argv(self, schema_path: Path, output_path: Path) -> list[str]:
        argv = [
            self.config.executable,
            "exec",
            "--ephemeral",
            "--json",
            "--color",
            "never",
            "--sandbox",
            self.config.sandbox,
            "--output-schema",
            str(schema_path),
            "--output-last-message",
            str(output_path),
            "-C",
            str(self.config.workspace),
        ]
        if self.config.ignore_user_config:
            argv.append("--ignore-user-config")
        if self.config.skip_git_repo_check:
            argv.append("--skip-git-repo-check")
        # Report stages consume the frozen payload and return SQL artifacts.
        # They never need developer tools or direct access to enterprise systems.
        for feature in ("shell_tool", "multi_agent", "apps", "plugins", "browser_use", "computer_use", "code_mode", "code_mode_host", "hooks", "memories"):
            argv.extend(("-c", f"features.{feature}=false"))
        argv.extend(("-c", 'web_search="disabled"', "-c", "tools.view_image=false"))
        argv.extend(("-c", f'model_reasoning_effort="{self.config.reasoning_effort}"'))
        if self.config.model:
            argv.extend(("--model", self.config.model))
        if self.config.profile:
            argv.extend(("--profile", self.config.profile))
        argv.append("-")
        return argv

    @staticmethod
    def _build_prompt(instructions: str, payload: Mapping[str, Any]) -> str:
        from report_agent.evidence.presentation import model_payload
        from report_agent.agents.payload_transport import restore_schema_records
        # Requirements stages may already have factored schema metadata. Compare
        # against the canonical restored payload, never an encoded envelope.
        value = restore_schema_records(model_payload(dict(payload)))
        serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        transport_note = ''
        if len(serialized) > 400000:
            from report_agent.agents.payload_transport import factor_schema_records, restore_schema_records
            encoded = factor_schema_records(value)
            if json.dumps(restore_schema_records(encoded), sort_keys=True, ensure_ascii=False) != json.dumps(value, sort_keys=True, ensure_ascii=False):
                raise ValueError('Schema transport is not lossless')
            serialized = json.dumps(encoded, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
            transport_note = ('\nSCHEMA TRANSPORT: A schema_records object marked '
                '__evoquery_shared_schema_fields_v1__ represents the complete original list. '
                'For each records entry, merge all common fields into that entry. '
                'No columns or references have been omitted; physical-schema rules apply to the restored records.\n')
        prompt = (
            "You are one bounded stage in an enterprise report pipeline. "
            "Return only the JSON object required by the supplied output schema. "
            "Do not access U8 or U9 directly, do not seek credentials, do not execute SQL, "
            "and do not include private chain-of-thought. Cite only evidence references "
            "present in the input.\n\n"
            f"ROLE INSTRUCTIONS:\n{instructions}\n\n"
            f"{transport_note}"
            "INPUT JSON:\n"
            f"{serialized}"
        )
        # Codex turn/start currently limits input to 1,048,576 characters.
        # Reject deterministically instead of paying for retries of the same input.
        if len(prompt) > 1_048_576:
            raise DeterministicHardFailure(
                f'Codex input exceeds input character limit: {len(prompt)} > 1048576; narrow evidence tables explicitly')
        if len(prompt.encode('utf-8')) > 1_048_576:
            raise DeterministicHardFailure('Codex input exceeds input byte limit: narrow evidence tables explicitly')
        return prompt

    @staticmethod
    def _parse_events(stdout: str) -> tuple[int, int, str, bool]:
        events = parse_codex_events(stdout)
        return events.input_tokens, events.output_tokens, events.thread_id, events.usage_known
