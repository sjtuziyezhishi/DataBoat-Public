"""Private launcher configuration. Paths are relative to the JSON file."""
import json
import os
from pathlib import Path

from bridge import Mock, MockFiles, Pilot
from gateway import DemoDirectory, Directory

KEYS = {
    "FEISHU_APP_ID", "FEISHU_APP_SECRET", "FEISHU_TENANT_ID", "FEISHU_DIRECTORY",
    "GATEWAY_DB", "BRIDGE_MODE", "WENSHU_ROOT", "MCP_OPEN_ID", "BACKEND_API_CONFIG",
}
PATH_KEYS = {"FEISHU_DIRECTORY", "GATEWAY_DB", "WENSHU_ROOT", "BACKEND_API_CONFIG"}


def load_config(path, credentials=None):
    path = Path(path).resolve()
    values = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(values, dict) or set(values) - KEYS:
        raise ValueError("配置包含未知字段")
    if any(not isinstance(value, str) for value in values.values()):
        raise ValueError("配置值必须为字符串")
    for key in PATH_KEYS & values.keys():
        if values[key]:
            values[key] = str((path.parent / values[key]).resolve())
    if credentials:
        app = json.loads(Path(credentials).read_text(encoding="utf-8"))
        if (not isinstance(app, dict) or set(app) != {"FEISHU_APP_ID", "FEISHU_APP_SECRET"}
                or not all(isinstance(value, str) and value for value in app.values())):
            raise ValueError("应用凭据文件格式不正确")
        values.update(app)
    return values


def bridge_from_environment():
    mode = os.environ.get("BRIDGE_MODE", "mock")
    if mode == "mock":
        return Mock()
    if mode == "demo":
        from demo_scenarios import DemoScenarios
        return DemoScenarios()
    if mode == "mock-files":
        return MockFiles()
    if mode == "backend-api":
        from backend_http_bridge import BackendHTTP
        return BackendHTTP(os.environ["BACKEND_API_CONFIG"])
    if mode == "backend-multi":
        from multi_http_bridge import MultiHTTP
        return MultiHTTP(os.environ["BACKEND_API_CONFIG"])
    if mode == "pilot":
        return Pilot(os.environ["WENSHU_ROOT"])
    raise ValueError("BRIDGE_MODE必须为mock、mock-files、demo、pilot、backend-api或backend-multi")


def directory_from_environment():
    if os.environ.get("BRIDGE_MODE") == "backend-multi":
        from multi_http_bridge import MultiClientDirectory
        return MultiClientDirectory(os.environ["BACKEND_API_CONFIG"])
    if os.environ.get("BRIDGE_MODE") == "backend-api":
        from backend_http_bridge import BackendHTTP, SingleAdminDirectory
        path=os.environ["BACKEND_API_CONFIG"]
        if BackendHTTP(path).config.get("single_admin_test") is True:
            return SingleAdminDirectory(path)
    if os.environ.get("BRIDGE_MODE") == "demo":
        return DemoDirectory(os.environ["FEISHU_TENANT_ID"], os.environ["FEISHU_APP_ID"])
    return Directory(os.environ["FEISHU_DIRECTORY"])
