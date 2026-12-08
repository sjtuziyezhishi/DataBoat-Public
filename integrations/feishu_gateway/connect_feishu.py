"""Private diagnostic connection. Only /ping triggers a connectivity reply."""
import argparse
import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

import requests
import lark_oapi as lark
from lark_oapi.core.log import logger

from bot import Transport
from process_lock import acquire

API = "https://open.feishu.cn/open-apis"


class Receipt:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()
        self.data = {"mode": "connectivity_only", "connected": False,
                     "inbound_messages": 0, "ping_replies": 0}

    def update(self, **values):
        with self.lock:
            self.data.update(values, updated_at=datetime.now(timezone.utc).isoformat())
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(self.data, ensure_ascii=False, indent=2))
            os.chmod(temporary, 0o600)
            temporary.replace(self.path)


class SafeLog(logging.Handler):
    def __init__(self, receipt):
        super().__init__()
        self.receipt = receipt

    def emit(self, record):
        # Never persist SDK connection URLs, headers, tokens or exception text.
        message = record.getMessage()
        if "connected to " in message and "disconnected to " not in message:
            self.receipt.update(connected=True, connection_status="connected")
        elif "disconnected to " in message:
            self.receipt.update(connected=False, connection_status="disconnected")
        elif "connect failed" in message:
            self.receipt.update(connected=False, connection_status="connect_failed")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("--credentials", required=True)
    parser.add_argument("--state", required=True)
    args = parser.parse_args()
    credentials = json.loads(Path(args.credentials).read_text())
    receipt = Receipt(args.state)
    worker_lock = acquire(args.state)
    receipt.update(connection_status="authenticating")

    session = requests.Session()
    response = session.post(API + "/auth/v3/tenant_access_token/internal",
                            json={"app_id": credentials["FEISHU_APP_ID"],
                                  "app_secret": credentials["FEISHU_APP_SECRET"]}, timeout=20)
    body = response.json()
    receipt.update(auth_code=body.get("code"), auth_http_status=response.status_code)
    if body.get("code") != 0 or not body.get("tenant_access_token"):
        raise RuntimeError("飞书应用认证未通过，请查看脱敏回执")
    headers = {"Authorization": "Bearer " + body["tenant_access_token"]}
    bot_info = session.get(API + "/bot/v3/info", headers=headers, timeout=20).json()
    receipt.update(bot_info_code=bot_info.get("code"))
    tenant_info = session.get(API + "/tenant/v2/tenant/query", headers=headers, timeout=20).json()
    tenant_key = tenant_info.get("data", {}).get("tenant", {}).get("tenant_key")
    receipt.update(tenant_info_code=tenant_info.get("code"), tenant_resolved=bool(tenant_key))
    if tenant_key:
        receipt.update(tenant_key=tenant_key)
    app = credentials["FEISHU_APP_ID"]
    client = lark.Client.builder().app_id(app).app_secret(credentials["FEISHU_APP_SECRET"]).build()

    def message(data):
        event = data.event
        incoming = event.message
        sender = event.sender
        if incoming.chat_type != "p2p" or sender.sender_type != "user":
            return
        if getattr(data.header, "app_id", None) != app or not data.header.event_id:
            return
        current_tenant = data.header.tenant_key
        if not current_tenant or (tenant_key and current_tenant != tenant_key):
            return
        receipt.update(inbound_messages=receipt.data["inbound_messages"] + 1,
                       last_event_id=data.header.event_id, tenant_key=current_tenant,
                       tenant_resolved=True)
        if incoming.message_type != "text":
            return
        if json.loads(incoming.content).get("text", "").strip() != "/ping":
            return
        import hashlib
        key = hashlib.md5(data.header.event_id.encode()).hexdigest()
        try:
            result = Transport(client).deliver(
                incoming.chat_id, key,
                {"type": "local", "text": "飞书连接测试通过。当前为连通性测试模式，问数后端尚待联调。"})
            receipt.update(ping_replies=receipt.data["ping_replies"] + 1,
                           last_send_receipt=result)
        except Exception as error:
            receipt.update(reply_error_type=type(error).__name__)

    handler = lark.EventDispatcherHandler.builder("", "").register_p2_im_message_receive_v1(message).build()
    # INFO observes successful WS establishment. All SDK output is filtered.
    logger.handlers[:] = [SafeLog(receipt)]
    logger.propagate = False
    ws = lark.ws.Client(app, credentials["FEISHU_APP_SECRET"],
                        event_handler=handler, log_level=lark.LogLevel.INFO)
    receipt.update(connection_status="connecting")
    ws.start()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # No credential-bearing exception messages or tracebacks.
        print(json.dumps({"startup_error_type": type(error).__name__}))
        raise SystemExit(1)
