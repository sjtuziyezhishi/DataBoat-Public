"""Report deployment readiness without printing private configuration values."""
import importlib.metadata
import json
import os
from pathlib import Path

from gateway import Actor, Directory


def inspect():
    required = ("FEISHU_APP_ID", "FEISHU_APP_SECRET", "FEISHU_TENANT_ID",
                "FEISHU_DIRECTORY", "GATEWAY_DB", "BRIDGE_MODE")
    demo = os.environ.get("BRIDGE_MODE") == "demo"
    if demo or os.environ.get("BRIDGE_MODE") in ("backend-api", "backend-multi"):
        required = tuple(key for key in required if key != "FEISHU_DIRECTORY")
    missing = [key for key in required if not os.environ.get(key)]
    directory_path = os.environ.get("FEISHU_DIRECTORY", "")
    directory_readable = False
    if directory_path:
        try:
            with open(directory_path, encoding="utf-8") as stream:
                config = json.load(stream)
            directory_readable = (isinstance(config, dict)
                                  and isinstance(config.get("people"), list)
                                  and isinstance(config.get("admins"), list)
                                  and isinstance(config.get("companies"), dict)
                                  and isinstance(config.get("departments"), dict))
        except (OSError, ValueError):
            pass
    demo_ready = demo and bool(os.environ.get("FEISHU_TENANT_ID") and os.environ.get("FEISHU_APP_ID"))
    if demo_ready:
        directory_readable = True
    report = {"authorization_mode": "synthetic_demo" if demo else "organization_directory",
              "demo_ready": demo_ready,
              "directory_readable": directory_readable, "missing_environment": missing, "dependencies": {}, "identity_ready": False,
              "backend_ready": False, "live_connection_tested": False}
    for name in ("lark-oapi", "mcp"):
        try:
            report["dependencies"][name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            report["dependencies"][name] = "missing"
    directory = os.environ.get("FEISHU_DIRECTORY")
    user = os.environ.get("MCP_OPEN_ID")
    if directory and user:
        try:
            Directory(directory).resolve(Actor(os.environ["FEISHU_TENANT_ID"],
                                               os.environ["FEISHU_APP_ID"], user))
            report["identity_ready"] = True
        except Exception as error:
            report["identity_error_type"] = type(error).__name__
    mode = os.environ.get("BRIDGE_MODE")
    if mode in ("mock", "mock-files", "demo"):
        report["backend_ready"] = True
        report["backend_mode"] = mode
    elif mode == "backend-api":
        report["backend_mode"] = "backend-api"
        try:
            from backend_http_bridge import BackendHTTP
            client = BackendHTTP(os.environ["BACKEND_API_CONFIG"])
            actor = Actor(**client.config["actor"])
            from configuration import directory_from_environment
            grant = directory_from_environment().resolve(actor)
            client.check_actor(grant, actor)
            report["backend_ready"] = True
            report["identity_ready"] = True
            report["backend_api_live_checked"] = False
            report["directory_readable"] = True
            if client.config.get("single_admin_test") is True:
                report["authorization_mode"] = "explicit_single_admin_test"
        except Exception as error:
            report["backend_api_error_type"] = type(error).__name__
    elif mode == "backend-multi":
        report["backend_mode"] = mode
        report["authorization_mode"] = "owner_approved_multi_principal"
        try:
            from multi_http_bridge import MultiHTTP
            client = MultiHTTP(os.environ["BACKEND_API_CONFIG"])
            health = client.health()
            report.update(backend_ready=True, identity_ready=True, directory_readable=True,
                          backend_api_live_checked=True, principals_checked=health['principals_checked'])
        except Exception as error:
            from result_status import safe_error_code
            report["backend_api_error_type"] = type(error).__name__
            report["backend_api_error_code"] = safe_error_code(error)
    elif mode == "pilot":
        root = Path(os.environ.get("WENSHU_ROOT", "/missing"))
        report["backend_ready"] = ((root / ".venv/bin/python").is_file()
                                   and (root / "src/wenshu/v2/agent.py").is_file())
        report["backend_mode"] = "pilot"
    else:
        report["backend_mode"] = "unconfigured"
    return report


if __name__ == "__main__":
    print(json.dumps(inspect(), ensure_ascii=False, indent=2))
