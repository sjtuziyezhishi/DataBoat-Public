import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from legacy_adapter import LegacyIngress
from mock_demo import ACTOR, setup


class LegacyAdapterTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.gateway = setup(Path(temporary.name))
        self.old_message = AsyncMock()
        self.old_card = AsyncMock()
        self.ingress = LegacyIngress(self.gateway, ACTOR.tenant, ACTOR.app,
                                     [ACTOR.open_id], self.old_message, self.old_card,
                                     legacy_commands=["/status"])

    async def test_pilot_question_is_original_and_deduplicated(self):
        message = SimpleNamespace(sender_id=ACTOR.open_id, chat_type="p2p",
                                  raw_content_type="text", content_text="那同比呢？",
                                  message_id="legacy-one", chat_id="private")
        first = await self.ingress.on_message(message)
        self.assertEqual(first, await self.ingress.on_message(message))
        self.old_message.assert_not_called()
        with self.gateway.db() as db:
            rows = db.execute("SELECT question,raw FROM jobs").fetchall()
        self.assertEqual([(r[0], r[1]) for r in rows], [("那同比呢？", "那同比呢？")])

    async def test_existing_commands_groups_and_files_keep_original_handler(self):
        for chat, content, text in [("p2p", "text", "/status A"),
                                    ("group", "text", "查销量"),
                                    ("p2p", "file", "")]:
            message = SimpleNamespace(sender_id=ACTOR.open_id, chat_type=chat,
                                      raw_content_type=content, content_text=text)
            await self.ingress.on_message(message)
        self.assertEqual(self.old_message.await_count, 3)

    async def test_old_card_delegates_and_new_card_requires_stable_event_id(self):
        old = SimpleNamespace(action=SimpleNamespace(value={"skill_id": 1}))
        await self.ingress.on_card_action(old)
        self.old_card.assert_awaited_once_with(old)
        new = SimpleNamespace(action=SimpleNamespace(value={"wenshu_token": "token"}),
                              operator=SimpleNamespace(open_id=ACTOR.open_id), chat_id="private")
        with self.assertRaises(PermissionError):
            await self.ingress.on_card_action(new)


    async def test_sdk_card_raw_header_is_used_for_retry_identity(self):
        from bridge import Mock
        message = SimpleNamespace(sender_id=ACTOR.open_id, chat_type="p2p",
                                  raw_content_type="text", content_text="看九月",
                                  message_id="one", chat_id="private")
        await self.ingress.on_message(message)
        self.gateway.work(Mock())
        with self.gateway.db() as db:
            token = db.execute("SELECT token FROM actions LIMIT 1").fetchone()[0]
        event = SimpleNamespace(action=SimpleNamespace(value={"wenshu_token": token}),
                                operator=SimpleNamespace(open_id=ACTOR.open_id), chat_id="private",
                                raw={"header": {"event_id": "official-callback"}})
        job = await self.ingress.on_card_action(event)
        self.assertEqual(job, await self.ingress.on_card_action(event))
        with self.gateway.db() as db:
            row = db.execute("SELECT question FROM jobs WHERE id=?", (job,)).fetchone()
        self.assertTrue(row["question"].startswith(("/save ", "/skip ")))
