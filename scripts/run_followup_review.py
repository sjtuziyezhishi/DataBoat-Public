"""Build and package a repaired second/third review using the formal feedback gate."""
import argparse
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from report_agent.review.followup_command import build_followup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("config", "output", "feedback-resolution", "feedback-archive"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--iteration", type=int, required=True)
    parser.add_argument("--parent-sha256", required=True)
    parser.add_argument("--feedback-ref", action="append", required=True)
    parser.add_argument("--model-settings", type=Path)
    args = parser.parse_args()
    settings = json.loads(args.model_settings.read_text(encoding="utf-8-sig")) if args.model_settings else None
    result = build_followup(args.config, args.output, args.iteration, args.parent_sha256,
        args.feedback_resolution, args.feedback_archive,
        feedback_refs=args.feedback_ref, model_settings=settings)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
