"""Preflight or optionally invoke the Codex report-agent runtime.

The default mode is local-only and consumes no model tokens. ``--live`` performs one
non-sensitive Requirement Agent call and therefore requires an authenticated Codex CLI.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from report_agent.agents.codex_exec import CodexExecClient, CodexExecConfig
from report_agent.agents.codex_stage import CodexStageAgent
from report_agent.agents.codecs import REPORT_SPEC_CODEC
from report_agent.agents.prompts import REQUIREMENT_PROMPT


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--workspace", type=Path,
        help="Isolated run directory. Defaults to a temporary empty directory in live mode.",
    )
    parser.add_argument(
        "--codex-home", type=Path,
        default=Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")),
    )
    parser.add_argument("--model", default="")
    parser.add_argument("--live", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    version = subprocess.run(
        ["codex", "--version"], capture_output=True, text=True, check=False, shell=False
    )
    if version.returncode != 0:
        print(json.dumps({"ready": False, "reason": "codex executable unavailable"}))
        return 1
    result = {"ready": True, "codex_version": version.stdout.strip(), "live": False}
    if args.live:
        context = {
            "report_id": "smoke-codex-runtime",
            "source_mode": "migration",
            "target_system": "U9",
            "source_report_id": "protected:smoke-source",
            "evidence": {},
        }
        temp_workspace = None
        workspace = args.workspace
        if workspace is None:
            temp_workspace = tempfile.TemporaryDirectory(prefix="evoquery-smoke-")
            workspace = Path(temp_workspace.name)
        try:
            client = CodexExecClient(CodexExecConfig(
                workspace=workspace,
                codex_home=args.codex_home,
                model=args.model,
                reasoning_effort="low",
                timeout_seconds=180,
            ))
            response = CodexStageAgent(
                "requirement", REQUIREMENT_PROMPT, REPORT_SPEC_CODEC, client, context=context
            ).run("Prepare a migration requirement for the protected smoke source.")
        finally:
            if temp_workspace is not None:
                temp_workspace.cleanup()
        result.update({
            "live": True,
            "artifact_type": type(response.artifact).__name__,
            "report_id": response.artifact.report_id,
            "total_tokens": response.usage.total_tokens,
        })
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
