"""Parse CLI JSONL without interpreting item payloads as billed turn usage."""

from dataclasses import dataclass
import json


@dataclass(frozen=True)
class CodexEvents:
    input_tokens: int = 0
    output_tokens: int = 0
    thread_id: str = ""
    usage_known: bool = False
    cached_input_tokens: int | None = None


def _token_count(value: object) -> bool:
    return type(value) is int and value >= 0


def parse_codex_events(stdout: str) -> CodexEvents:
    inputs = outputs = cached = completed = 0
    malformed = False
    cache_known = True
    thread_id = ""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            # Python also rejects excessively large integer literals and nesting.
            # A damaged JSON event may contain usage; do not certify partial totals.
            if line.lstrip().startswith(("{", "[")):
                malformed = True
            continue
        if not isinstance(event, dict):
            # CLI events must be objects. Do not rely on interpreter-specific
            # nesting limits to reject arrays or certify an incomplete stream.
            malformed = True
            continue
        if event.get("type") == "thread.started" and isinstance(event.get("thread_id"), str):
            thread_id = event["thread_id"]
        if event.get("type") != "turn.completed":
            continue
        usage = event.get("usage")
        if not isinstance(usage, dict) or not all(
            _token_count(usage.get(key)) for key in ("input_tokens", "output_tokens")
        ):
            malformed = True
            continue
        completed += 1
        inputs += usage["input_tokens"]
        outputs += usage["output_tokens"]
        cache = usage.get("cached_input_tokens")
        if _token_count(cache) and cache <= usage["input_tokens"]:
            cached += cache
        else:
            cache_known = False
    known = completed > 0 and not malformed
    return CodexEvents(inputs, outputs, thread_id, known,
                       cached if known and cache_known else None)
