"""Run the administrator-configured registered SELECT-only evaluator."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from report_agent.evaluation.registered_broker import main

if __name__ == '__main__':
    raise SystemExit(main())
