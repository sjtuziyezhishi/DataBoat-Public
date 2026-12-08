"""Foreground launcher for a private, independently configured deployment."""
import argparse
import json
import os
import sys
from pathlib import Path

from configuration import load_config
from preflight import inspect


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--credentials")
    parser.add_argument("--service", choices=("bot", "worker", "mcp"), default="bot")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        os.environ.update(load_config(args.config, args.credentials))
        report = inspect()
        required = {
            "bot": ("FEISHU_APP_ID", "FEISHU_APP_SECRET", "FEISHU_TENANT_ID",
                    "FEISHU_DIRECTORY", "GATEWAY_DB", "BRIDGE_MODE"),
            "worker": ("FEISHU_DIRECTORY", "GATEWAY_DB", "BRIDGE_MODE"),
            "mcp": ("FEISHU_APP_ID", "FEISHU_TENANT_ID", "MCP_OPEN_ID",
                    "FEISHU_DIRECTORY", "GATEWAY_DB"),
        }[args.service]
        if os.environ.get("BRIDGE_MODE") == "demo":
            required = tuple(key for key in required if key != "FEISHU_DIRECTORY")
            required = (*required, "FEISHU_APP_ID", "FEISHU_TENANT_ID")
        if os.environ.get("BRIDGE_MODE") in ("backend-api", "backend-multi"):
            required=tuple(key for key in required if key != "FEISHU_DIRECTORY") + ("BACKEND_API_CONFIG",)
        missing = sorted({key for key in required if not os.environ.get(key)})
        report["missing_environment"] = missing
        report["service"] = args.service
        if args.check:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        backend_required = args.service != "mcp"
        if (missing or (backend_required and not report["backend_ready"])
                or not report["directory_readable"]):
            if not args.check:
                print(json.dumps({"startup": "configuration_incomplete", "missing": missing,
                                  "backend_ready": report["backend_ready"],
                                  "directory_readable": report["directory_readable"]}), file=sys.stderr)
            return 1
        if args.check:
            return 0
        database = Path(os.environ["GATEWAY_DB"])
        database.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        entry = {"bot": "bot.py", "worker": "worker.py", "mcp": "mcp_server.py"}[args.service]
        os.execv(sys.executable, [sys.executable, "-B", str(Path(__file__).with_name(entry))])
    except Exception as error:
        print(json.dumps({"startup_error_type": type(error).__name__}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
