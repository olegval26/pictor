import os
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from aiogram import Bot
from aiogram.types import Update

with patch.dict(os.environ, {"BOT_TOKEN": "123456:placeholder", "GROQ_API_KEY": "test-key"}):
    import telegram as pictor


class PaginationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cwd = os.getcwd()
        os.chdir(tmp.name)
        self.addCleanup(os.chdir, cwd)
        pictor.init_db()
        self.bot = Bot(token="123456:placeholder")
        self.addAsyncCleanup(self.bot.session.close)

    def seed(self, count, chat=-100123):
        with sqlite3.connect("bot_images.db") as db:
            db.executemany("INSERT INTO images (file_id, tags, chat_id) VALUES (?, ?, ?)",
                           [(f"image-{chat}-{i}", "кот, 100%", chat) for i in range(count)])

    async def query(self, query="", offset="", user=10):
        update = Update.model_validate({
            "update_id": 1,
            "inline_query": {
                "id": "test", "from": {"id": user, "is_bot": False, "first_name": "Test"},
                "query": query, "offset": offset,
            },
        }, context={"bot": self.bot})
        with patch.object(type(self.bot), "__call__", AsyncMock(return_value=True)) as outgoing:
            await pictor.dp.feed_update(self.bot, update)
            return outgoing.call_args.args[0]

    async def test_recent_pages_stay_stable_after_new_upload(self):
        self.seed(23)
        first = await self.query()
        self.seed(1, chat=-100456)
        second = await self.query(offset=first.next_offset)
        third = await self.query(offset=second.next_offset)
        ids = [int(result.id) for page in [first, second, third] for result in page.results]
        self.assertEqual(ids, list(range(23, 0, -1)))
        self.assertFalse(third.next_offset)

    async def test_private_search_paginates_without_returning_other_channel(self):
        self.seed(51)
        self.seed(5, chat=-100456)
        with patch.multiple(pictor, ARCHIVE_CHANNEL_ID=-100123, ALLOWED_USER_IDS={10}):
            first = await self.query("кот 100%")
            second = await self.query("кот 100%", first.next_offset)
            denied = await self.query("кот", first.next_offset, user=99)
        self.assertEqual((len(first.results), len(second.results)), (50, 1))
        self.assertTrue(all(x.photo_file_id.startswith("image--100123-")
                            for x in first.results + second.results))
        self.assertFalse(second.next_offset)
        self.assertEqual(denied.results, [])
        self.assertEqual(first.cache_time, 0)

    async def test_invalid_cursor_returns_empty_without_error(self):
        self.seed(3)
        for value in ("-1", "invalid", "9223372036854775808", "0001"):
            with self.subTest(value=value):
                result = await self.query(offset=value)
                self.assertEqual(result.results, [])
