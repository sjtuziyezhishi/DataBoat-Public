"""Preflight or run the architecture variant frozen by this experiment branch."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from report_agent.agents.codex_exec import CodexExecClient, CodexExecConfig
from report_agent.experiments.manifest import load_experiment_config
from report_agent.orchestration.codex_factory import CodexAgentContext, CodexVariantFactory
from report_agent.orchestration.variants import VariantContext


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", type=Path, default=ROOT / "configs" / "experiment-variant.json"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--live", action="store_true")
    parser.add_argument(
        "--codex-home", type=Path,
        default=Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")),
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        config = load_experiment_config(args.config)
    except ValueError as exc:
        print(f"Experiment configuration error: {exc}", file=sys.stderr)
        return 2

    output = config.to_dict()
    output.update({"mode": "preflight", "codex_invoked": False})
    if args.live:
        with tempfile.TemporaryDirectory(prefix="evoquery-experiment-") as temp_dir:
            client = CodexExecClient(CodexExecConfig(
                workspace=Path(temp_dir),
                codex_home=args.codex_home,
                model=config.model,
                reasoning_effort=config.reasoning_effort,
            ))
            agent_context = CodexAgentContext(
                report_id="experiment-smoke",
                source_mode="migration",
                target_system="U9",
                source_report_id="protected:experiment-smoke",
                evidence={},
                max_rows=config.max_rows,
                retry_budget=config.retry_budget,
            )
            runner = CodexVariantFactory(client, agent_context).build(config.variant)
            result = runner.run(VariantContext(
                run_id=f"experiment-smoke:{config.variant.value}",
                report_id="experiment-smoke",
                request_text="Prepare a non-sensitive migration report candidate.",
            ))
        output.update({
            "mode": "live",
            "codex_invoked": True,
            "state": result.state,
            "total_tokens": result.total_tokens,
            "token_usage_complete": result.usage_complete,
        })
    print(json.dumps(output, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
