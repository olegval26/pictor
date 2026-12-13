"""Private archive internet features through aiogram without any live requests."""
from dataclasses import replace
from datetime import datetime, timezone
import asyncio
import io
import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram import Bot
from aiogram.methods import AnswerCallbackQuery, AnswerInlineQuery, EditMessageText, SendMessage
from aiogram.types import Message, Update

with patch.dict(os.environ, {"BOT_TOKEN": "123456:placeholder", "GROQ_API_KEY": "test-key"}):
    import telegram as pictor
from pictor_config import load_settings
from pictor_search import VisionTags


class InternetLookupFlow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cwd = os.getcwd()
        os.chdir(tmp.name)
        self.addCleanup(os.chdir, cwd)
        pictor.init_db()
        self.me = {"id": 11, "is_bot": False, "first_name": "Allowed"}
        self.peer = dict(self.me, id=12)
        self.outsider = dict(self.me, id=50)
        self.chat = {"id": -1001234567890, "title": "Synthetic", "type": "channel"}
        self.date = int(datetime.now(timezone.utc).timestamp())
        self.bot = Bot(token="123456:placeholder")
        self.addAsyncCleanup(self.bot.session.close)
        self.outgoing = []
        self.original_id = None
        self.config = replace(pictor.settings, brave_key="mock-brave", tineye_key="mock-tineye")
        self.photo_bytes = b"synthetic-photo"
        fake_file = AsyncMock(return_value=SimpleNamespace(file_path="test", file_size=len(self.photo_bytes)))
        self.download = AsyncMock(return_value=io.BytesIO(self.photo_bytes))
        self.vision = AsyncMock(return_value=VisionTags(
            ["architecture"], "Изображение здания", ["Woolworth Building", "New York"]
        ))
        self.web = AsyncMock(return_value=(SimpleNamespace(
            tag="woolworth building", sources=("https://one.example/a", "https://two.example/b")
        ),))
        self.reverse = AsyncMock(return_value=("https://archive.example/photo",))
        self.patchers = [
            patch.multiple(pictor, settings=self.config, bot=self.bot, ARCHIVE_CHANNEL_ID=self.chat["id"],
                           ALLOWED_USER_IDS={11, 12}, analyze_photo=self.vision,
                           corroborate_web_search=self.web, find_image_sources=self.reverse,
                           web_tasks={}, reverse_prompts={}, reverse_in_flight=set()),
            patch.object(type(self.bot), "__call__", AsyncMock(side_effect=self.telegram_api)),
            patch.object(self.bot, "get_file", fake_file),
            patch.object(self.bot, "download_file", self.download),
        ]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    async def telegram_api(self, method, **_kwargs):
        self.outgoing.append(method)
        if isinstance(method, SendMessage):
            message_id = 100 + len(self.outgoing)
            if self.original_id is None:
                self.original_id = message_id
            return Message.model_validate(
                {"message_id": message_id, "date": self.date, "chat": self.chat,
                 "text": method.text}, context={"bot": self.bot},
            )
        if isinstance(method, (AnswerInlineQuery, AnswerCallbackQuery, EditMessageText)):
            return True
        self.fail(f"Unexpected Telegram call: {type(method).__name__}")

    async def feed(self, **args):
        await pictor.dp.feed_update(self.bot, Update.model_validate(
            dict(update_id=len(self.outgoing) + 1, **args), context={"bot": self.bot}))

    async def upload(self):
        await self.feed(channel_post={
            "message_id": 20, "chat": self.chat, "date": self.date,
            "caption": "#ручной",
            "photo": [{"file_id": "sample", "file_unique_id": "unique", "width": 40, "height": 40}],
        })

    async def click(self, data, who=None, message_id=None):
        await self.feed(callback_query={
            "id": str(len(self.outgoing)), "from": who or self.me, "data": data,
            "chat_instance": "synthetic",
            "message": {"message_id": message_id or self.original_id,
                        "date": self.date, "chat": self.chat, "text": "Status"},
        })

    async def drain_web(self):
        tasks = list(pictor.web_tasks.values())
        if tasks:
            await asyncio.wait_for(asyncio.gather(*tasks), 2)

    async def test_source_backed_tag_is_searchable_and_links_stay_in_archive(self):
        await self.upload()
        await self.drain_web()
        self.web.assert_awaited_once()
        key, _api, _model, text_query = self.web.call_args.args[1:]
        self.assertEqual(key, "mock-brave")
        self.assertIn("Woolworth", text_query)
        self.assertNotIn("ручной", text_query)
        self.reverse.assert_not_awaited()
        self.download.assert_not_awaited()
        with sqlite3.connect("bot_images.db") as db:
            self.assertEqual(db.execute("SELECT tags FROM images").fetchone()[0],
                             "ручной, architecture, woolworth building")
        await self.feed(inline_query={"id": "q", "from": self.me,
                                     "query": "woolworth building", "offset": ""})
        self.assertEqual([x.photo_file_id for x in self.outgoing[-1].results], ["sample"])
        await self.click("web_sources:1", who=self.outsider)
        self.assertIsInstance(self.outgoing[-1], AnswerCallbackQuery)
        await self.click("web_sources:1", message_id=self.original_id + 100)
        self.assertIsInstance(self.outgoing[-1], AnswerCallbackQuery)
        await self.click("web_sources:1")
        self.assertIsInstance(self.outgoing[-1], SendMessage)
        self.assertIn("https://one.example/a", self.outgoing[-1].text)

    async def test_reverse_requires_same_person_and_fresh_confirmation_and_is_cached(self):
        await self.upload()
        await self.drain_web()
        await self.click("reverse_go:1")  # fabricated/preemptive callback
        await self.click("reverse_ask:1", who=self.outsider)
        self.download.assert_not_awaited()
        await self.click("reverse_ask:1")
        prompt_id = 100 + len(self.outgoing)
        self.assertIn("копию этого фото в TinEye", self.outgoing[-1].text)
        self.download.assert_not_awaited()
        await self.click("reverse_go:1", who=self.peer, message_id=prompt_id)
        self.download.assert_not_awaited()
        await self.click("reverse_go:1", message_id=prompt_id)
        self.download.assert_awaited_once()
        self.reverse.assert_awaited_once()
        self.assertEqual(self.reverse.call_args.args[1:], ("mock-tineye", self.photo_bytes))
        self.assertIsInstance(self.outgoing[-1], EditMessageText)
        self.assertIn("https://archive.example/photo", self.outgoing[-1].text)
        await self.click("reverse_go:1", message_id=prompt_id)
        await self.click("reverse_ask:1")
        self.reverse.assert_awaited_once()
        self.assertIn("https://archive.example/photo", self.outgoing[-1].text)

    async def test_web_failure_keeps_original_saved_tags(self):
        self.web.side_effect = TimeoutError
        await self.upload()
        await self.drain_web()
        self.assertEqual(sum(isinstance(x, SendMessage) for x in self.outgoing), 1)
        with sqlite3.connect("bot_images.db") as db:
            self.assertEqual(db.execute("SELECT tags FROM images").fetchone()[0],
                             "ручной, architecture")
        self.reverse.assert_not_awaited()

    async def test_deleting_during_web_lookup_cannot_restore_photo(self):
        async def delete_while_pending(*_args):
            with sqlite3.connect("bot_images.db") as db:
                db.execute("DELETE FROM images")
            return (SimpleNamespace(tag="building", sources=("https://one.example",)),)
        self.web.side_effect = delete_while_pending
        await self.upload()
        await self.drain_web()
        with sqlite3.connect("bot_images.db") as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM images").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM image_lookup").fetchone(), (0,))


class ProviderConfigTest(unittest.TestCase):
    def test_external_lookups_are_off_by_default_and_reject_public_archive(self):
        env = {"BOT_TOKEN": "123456:placeholder", "GROQ_API_KEY": "key"}
        self.assertIsNone(load_settings(env).brave_key)
        self.assertIsNone(load_settings(env).tineye_key)
        for key in ("PICTOR_BRAVE_API_KEY", "PICTOR_TINEYE_API_KEY"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "private"):
                load_settings(dict(env, **{key: "x"}))
