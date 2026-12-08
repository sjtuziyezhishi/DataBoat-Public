"""Callbacks for the authenticated legacy FeishuChannel event format.

The host registers these callbacks once, replacing its original registrations.
Tenant/app binding and pilot IDs come from private server configuration.
"""
import asyncio
from gateway import Actor


class LegacyIngress:
    def __init__(self, gateway, tenant, app, pilot_ids, old_message, old_card,
                 legacy_commands=()):
        self.gateway = gateway
        self.tenant = tenant
        self.app = app
        self.pilot_ids = frozenset(pilot_ids)
        self.old_message = old_message
        self.old_card = old_card
        self.legacy_commands = frozenset(legacy_commands)

    async def on_message(self, message):
        question = getattr(message, "content_text", "")
        sender = getattr(message, "sender_id", "")
        command = question.split(maxsplit=1)[0] if question.strip() else ""
        if (getattr(message, "chat_type", None) != "p2p"
                or getattr(message, "raw_content_type", None) != "text"
                or sender not in self.pilot_ids or command in self.legacy_commands):
            return await self.old_message(message)
        if not question.strip() or getattr(message, "sender_type", "user") != "user":
            return None
        # FeishuChannel has already authenticated the source. Message IDs are
        # stable across redelivery, unlike random callback-local UUIDs.
        return await asyncio.to_thread(
            self.gateway.submit, Actor(self.tenant, self.app, sender),
            message.chat_id, message.message_id, message.message_id, question, question,
        )

    async def on_card_action(self, event):
        value = getattr(getattr(event, "action", None), "value", None)
        token = value.get("wenshu_token") if isinstance(value, dict) else None
        if not token:
            return await self.old_card(event)
        sender = getattr(getattr(event, "operator", None), "open_id", "")
        raw = getattr(event, "raw", {}) or {}
        event_id = getattr(event, "event_id", None) or raw.get("header", {}).get("event_id")
        if sender not in self.pilot_ids or not event_id:
            raise PermissionError("卡片操作者或稳定事件标识不可用")
        return await asyncio.to_thread(
            self.gateway.submit, Actor(self.tenant, self.app, sender),
            event.chat_id, event_id, "card:" + event_id, "", "", token=token,
        )
