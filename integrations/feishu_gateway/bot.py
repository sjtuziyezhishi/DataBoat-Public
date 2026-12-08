import json
import os
import threading
import time
import uuid
from pathlib import Path

from configuration import bridge_from_environment, directory_from_environment
from process_lock import acquire
from delivery_errors import DeliveryAPIError
from gateway import Actor, Gateway


from presentation import card, plan_messages

class Transport:
    def __init__(self, client, files=None, app_id=None, gateway=None):
        self.client = client
        self.files = files
        self.app_id = app_id
        self.gateway = gateway

    def deliver(self, chat, key, payload):
        return self.deliver_parts(chat, key, payload, lambda index: None, lambda index, receipt, *args: None)

    def deliver_parts(self, chat, key, payload, load_receipt, save_receipt):
        from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody

        if payload["type"] == "file":
            return self.deliver_file(chat, key, payload, load_receipt, save_receipt)
        parts = self.gateway.message_plan(key, payload) if self.gateway is not None else plan_messages(payload)
        if (payload["type"] == "progress" and self.gateway is not None
                and len(parts) == 1 and parts[0][0] == "interactive"):
            return self.deliver_progress(chat, key, payload, parts[0][1], load_receipt, save_receipt)
        receipts = []
        for index, (kind, content) in enumerate(parts):
            saved = load_receipt(index)
            if saved:
                receipts.append(saved)
                continue
            body = (CreateMessageRequestBody.builder().receive_id(chat)
                    .msg_type(kind).content(json.dumps(content, ensure_ascii=False))
                    .uuid(uuid.uuid5(uuid.UUID(hex=key), str(index)).hex).build())
            request = CreateMessageRequest.builder().receive_id_type("chat_id").request_body(body).build()
            response = self.client.im.v1.message.create(request)
            if not response.success():
                raise DeliveryAPIError("message_create", getattr(response, "code", None))
            receipt = response.data.message_id
            save_receipt(index, receipt)
            receipts.append(receipt)
        return json.dumps(receipts)

    def deliver_progress(self, chat, key, payload, content, load_receipt, save_receipt):
        from lark_oapi.api.im.v1 import (
            CreateMessageRequest, CreateMessageRequestBody, PatchMessageRequest, PatchMessageRequestBody,
        )
        saved = load_receipt(0)
        if saved:
            return json.dumps([saved])
        with self.gateway.db() as db:
            prior = db.execute("SELECT message_id FROM progress_cards WHERE job=?",
                               (payload["_job_id"],)).fetchone()
        if prior:
            body = PatchMessageRequestBody.builder().content(json.dumps(content, ensure_ascii=False)).build()
            request = PatchMessageRequest.builder().message_id(prior["message_id"]).request_body(body).build()
            response = self.client.im.v1.message.patch(request)
            if not response.success():
                raise DeliveryAPIError("message_patch", getattr(response, "code", None))
            receipt = prior["message_id"]
        else:
            body = (CreateMessageRequestBody.builder().receive_id(chat).msg_type("interactive")
                    .content(json.dumps(content, ensure_ascii=False))
                    .uuid(uuid.uuid5(uuid.UUID(hex=key), "0").hex).build())
            request = CreateMessageRequest.builder().receive_id_type("chat_id").request_body(body).build()
            response = self.client.im.v1.message.create(request)
            if not response.success():
                raise DeliveryAPIError("message_create", getattr(response, "code", None))
            receipt = response.data.message_id
        save_receipt(0, receipt, True)
        return json.dumps([receipt])

    def deliver_file(self, chat, key, payload, load_receipt, save_receipt):
        from lark_oapi.api.im.v1 import (
            CreateFileRequest, CreateFileRequestBody, CreateMessageRequest, CreateMessageRequestBody,
        )
        if self.files is None or not self.app_id:
            raise RuntimeError("文件发送器未配置")
        saved = load_receipt(0)
        if saved:
            return json.dumps([saved])
        identity, job = payload["file_id"], payload["_job_id"]
        owned = self.files.owned(identity, job)
        file_key = self.files.upload_key(identity, job, self.app_id)
        # Verify bytes even when reusing a prior upload.
        with self.files.open(identity, job) as stream:
            if not file_key:
                body = (CreateFileRequestBody.builder().file_type("stream")
                        .file_name(owned["name"]).file(stream).build())
                response = self.client.im.v1.file.create(CreateFileRequest.builder().request_body(body).build())
                if not response.success():
                    raise DeliveryAPIError("file_upload", getattr(response, "code", None))
                file_key = response.data.file_key
                self.files.remember_upload(identity, job, self.app_id, file_key)
        load_receipt(0)  # Recheck authorization after the network upload.
        body = (CreateMessageRequestBody.builder().receive_id(chat).msg_type("file")
                .content(json.dumps({"file_key": file_key}))
                .uuid(uuid.uuid5(uuid.UUID(hex=key), "file").hex).build())
        request = CreateMessageRequest.builder().receive_id_type("chat_id").request_body(body).build()
        response = self.client.im.v1.message.create(request)
        if not response.success():
            raise DeliveryAPIError("file_message_create", getattr(response, "code", None))
        save_receipt(0, response.data.message_id)
        return json.dumps([response.data.message_id])


def loop(operation):
    while True:
        try:
            active = operation()
        except Exception:
            active = False
        time.sleep(0.25 if not active else 0.05)


def main(control=None):
    os.umask(0o077)
    import lark_oapi as lark

    app = os.environ["FEISHU_APP_ID"]
    secret = os.environ["FEISHU_APP_SECRET"]
    tenant = os.environ["FEISHU_TENANT_ID"]
    bridge = bridge_from_environment()
    store = Path(os.environ.get("GATEWAY_DB", f"private/{type(bridge).__name__.lower()}.sqlite"))
    store.parent.mkdir(parents=True, exist_ok=True)
    gateway = Gateway(store, directory_from_environment())

    def actor(header, open_id):
        if (header.tenant_key == tenant and getattr(header, "app_id", app) == app
                and open_id and header.event_id):
            return Actor(tenant, app, open_id)

    def message(data):
        inbound = data.event.message
        sender = data.event.sender
        if inbound.chat_type != "p2p" or inbound.message_type != "text" or sender.sender_type != "user":
            return
        owner = actor(data.header, sender.sender_id.open_id)
        question = json.loads(inbound.content).get("text")
        if owner and isinstance(question, str) and question.strip():
            gateway.submit(owner, inbound.chat_id, data.header.event_id, inbound.message_id,
                           question, question, getattr(inbound, "thread_id", None) or "")

    def action(data):
        from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTriggerResponse
        inbound = data.event
        owner = actor(data.header, inbound.operator.open_id)
        token = (inbound.action.value or {}).get("wenshu_token")
        if owner and isinstance(token, str) and inbound.context.open_chat_id:
            event_id = data.header.event_id
            gateway.submit(owner, inbound.context.open_chat_id, event_id, "card:" + event_id,
                           "", "", token=token)
        return P2CardActionTriggerResponse({})

    handler = (lark.EventDispatcherHandler.builder("", "")
               .register_p2_im_message_receive_v1(message)
               .register_p2_card_action_trigger(action).build())
    client = lark.Client.builder().app_id(app).app_secret(secret).build()
    worker_lock = acquire(store)
    gateway.recover()
    for operation in (lambda: gateway.work(bridge), lambda: gateway.send(Transport(client, gateway.files, app, gateway))):
        threading.Thread(target=loop, args=(control.wrap(operation) if control else operation,), daemon=True).start()
    if control:
        control.ready()
    lark.ws.Client(app, secret, event_handler=handler, log_level=lark.LogLevel.WARNING).start()


if __name__ == "__main__":
    main()
