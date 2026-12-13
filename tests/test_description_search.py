"""Description and typo search through aiogram with synthetic SQLite data."""
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram import Bot
from aiogram.methods import AnswerInlineQuery, SendMessage
from aiogram.types import Message, Update

from pictor_search import parse_vision_response

with patch.dict(os.environ, {"BOT_TOKEN": "123456:placeholder", "GROQ_API_KEY": "test-key"}):
    import telegram as pictor


class DescriptionSearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cwd = os.getcwd()
        os.chdir(tmp.name)
        self.addCleanup(os.chdir, cwd)
        self.bot = Bot(token="123456:placeholder")
        self.addAsyncCleanup(self.bot.session.close)
        self.chat = {"id": -100123, "type": "channel", "title": "Synthetic archive"}
        self.date = int(datetime.now(timezone.utc).timestamp())
        self.user = {"id": 10, "is_bot": False, "first_name": "Operator"}
        self.addCleanup(patch.stopall)
        patch.multiple(pictor, ARCHIVE_CHANNEL_ID=self.chat["id"], ALLOWED_USER_IDS={10}).start()
        self.outgoing = patch.object(type(self.bot), "__call__", AsyncMock(side_effect=self.telegram_api)).start()
        pictor.init_db()

    async def telegram_api(self, method, **_kwargs):
        if isinstance(method, SendMessage):
            return Message.model_validate(
                {"message_id": 13, "date": self.date, "chat": self.chat, "text": method.text},
                context={"bot": self.bot},
            )
        if isinstance(method, AnswerInlineQuery):
            return True
        self.fail(f"Unexpected Telegram call: {type(method).__name__}")

    async def feed(self, update_id, **event):
        update = Update.model_validate({"update_id": update_id, **event}, context={"bot": self.bot})
        await pictor.dp.feed_update(self.bot, update)
        return self.outgoing.call_args.args[0]

    async def find(self, query, offset="", user=None):
        answer = await self.feed(2, inline_query={"id": "test", "from": user or self.user,
                                                   "query": query, "offset": offset})
        return [r.photo_file_id for r in answer.results], answer.next_offset

    def seed(self, rows):
        with closing(sqlite3.connect("bot_images.db")) as db, db:
            db.executemany("INSERT INTO images (file_id,tags,description,chat_id) VALUES (?,?,?,?)", rows)

    async def test_real_dispatcher_upload_indexes_single_vision_description_and_keeps_old_tag(self):
        result = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({
            "tags": ["животное", "animal"], "description": "Кот на подоконнике смотрит на птицу.",
        })))])
        create = AsyncMock(return_value=result)
        fake_media_bot = SimpleNamespace(
            get_file=AsyncMock(return_value=SimpleNamespace(file_path="test.jpg")),
            download_file=AsyncMock(return_value=io.BytesIO(b"synthetic-image-placeholder")),
        )
        with (patch.object(pictor, "bot", fake_media_bot),
              patch.object(pictor, "api_client", SimpleNamespace(chat=SimpleNamespace(
                  completions=SimpleNamespace(create=create))))):
            await self.feed(1, channel_post={
                "message_id": 12, "date": self.date, "chat": self.chat, "caption": "#орбита",
                "photo": [{"file_id": "sample-file", "file_unique_id": "unique",
                           "width": 1, "height": 1}],
            })
        create.assert_awaited_once()
        self.assertIn("description", create.call_args.kwargs["messages"][0]["content"])
        self.assertEqual((await self.find("где кот на подоконике"))[0], ["sample-file"])
        self.assertEqual((await self.find("орбита"))[0], ["sample-file"])
        with closing(sqlite3.connect("bot_images.db")) as db:
            self.assertEqual(db.execute("SELECT description FROM images").fetchone()[0],
                             "Кот на подоконнике смотрит на птицу.")

    async def test_old_tags_remain_searchable_and_short_words_do_not_fuzz(self):
        c = self.chat["id"]
        self.seed([("old-space", "космос", "", c), ("cat", "кот", "", c)])
        self.assertEqual((await self.find("космс"))[0], ["old-space"])
        self.assertEqual((await self.find("косомс"))[0], ["old-space"])
        self.assertEqual((await self.find("кит"))[0], [])

    async def test_private_description_does_not_expose_other_archive_or_nonmember(self):
        c = self.chat["id"]
        self.seed([
            ("allowed", "животное", "Кот в шоке", c),
            ("foreign", "животное", "Кот в шоке", -100999),
            ("unknown", "животное", "Кот в шоке", None),
        ])
        self.assertEqual((await self.find("мем, где кот в шоке"))[0], ["allowed"])
        unauthorized = dict(self.user, id=99)
        self.assertEqual((await self.find("мем, где кот в шоке", user=unauthorized))[0], [])

    async def test_pagination_moves_from_exact_tags_to_descriptions_without_duplicates(self):
        c = self.chat["id"]
        self.seed([(f"exact-{i}", "кот шок", "Кот в шоке", c) for i in range(52)] +
                  [(f"soft-{i}", "животное", "Кот в шоке", c) for i in range(53)])
        first, a = await self.find("кот шок")
        second, b = await self.find("кот шок", a)
        third, end = await self.find("кот шок", b)
        self.assertEqual((len(first), len(second), len(third)), (50, 50, 5))
        self.assertTrue(all(x.startswith("exact-") for x in first + second[:2]))
        self.assertTrue(all(x.startswith("soft-") for x in second[2:] + third))
        self.assertEqual(len(set(first + second + third)), 105)
        self.assertFalse(end)

    async def test_soft_window_is_bounded_but_exact_older_tags_still_work(self):
        c = self.chat["id"]
        self.seed([("old", "unique-marker", "Кот в шоке", c)] +
                  [(f"new-{i}", "камень", "", c) for i in range(405)])
        self.assertEqual((await self.find("мем, где кот в шоке"))[0], [])
        self.assertEqual((await self.find("unique-marker"))[0], ["old"])

    async def test_legacy_reanalysis_never_erases_description(self):
        saved = pictor.save_photo_tags("unique", ["manual"], create=True)
        rid = saved[0]
        ai = parse_vision_response('{"tags":["auto"],"description":"Кот в шоке"}')
        pictor.save_photo_tags("unique", ai, expected_id=rid, vision_done=True)
        pictor.save_photo_tags("unique", ["next"], expected_id=rid, vision_done=True)
        self.assertEqual((await self.find("где кот в шоке"))[0], ["unique"])
        self.assertEqual((await self.find("manual next"))[0], ["unique"])


class VisionParsingTests(unittest.TestCase):
    def test_json_fence_and_legacy_comma_list(self):
        raw = '```json\n{"tags":["Кот","Cat"],"description":"Кот   ест. "}\n```'
        annotated = parse_vision_response(raw)
        self.assertEqual(annotated, ["кот", "cat"])
        self.assertEqual(annotated.description, "Кот ест.")
        old = parse_vision_response(" Кот, Cat ")
        self.assertEqual(old, ["кот", "cat"])
        self.assertEqual(old.description, "")
