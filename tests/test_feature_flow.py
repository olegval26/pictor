"""Description search and duplicate suggestions together through aiogram."""
from datetime import datetime, timezone
import io
import json
import os
import random
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from aiogram import Bot
from aiogram.methods import AnswerInlineQuery, GetFile, SendMessage
from aiogram.types import File, Message, Update
from openai import AsyncOpenAI
from PIL import Image, ImageDraw

with patch.dict(os.environ, {"BOT_TOKEN": "123456:placeholder", "GROQ_API_KEY": "test-key"}):
    import telegram as pictor


def image_pair():
    rng = random.Random(12)
    im = Image.new("RGB", (432, 336), "#f6e8d0")
    draw = ImageDraw.Draw(im)
    for _ in range(45):
        x, y = rng.randrange(390), rng.randrange(270)
        draw.ellipse((x, y, x + rng.randrange(15, 44), y + rng.randrange(10, 64)),
                     fill=tuple(rng.randrange(24, 200) for _ in range(3)))
    first, second = io.BytesIO(), io.BytesIO()
    im.save(first, "JPEG", quality=94)
    im.resize((270, 210), Image.Resampling.LANCZOS).save(second, "JPEG", quality=72)
    return {"first": first.getvalue(), "second": second.getvalue()}


class FeatureFlowTest(unittest.IsolatedAsyncioTestCase):
    async def test_private_description_and_duplicate_suggestions_share_one_upload_flow(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cwd = os.getcwd()
        os.chdir(tmp.name)
        self.addCleanup(os.chdir, cwd)
        bot = Bot(token="123456:placeholder")
        self.addAsyncCleanup(bot.session.close)
        chat = {"id": -1001234567890, "type": "channel", "title": "Synthetic private archive"}
        user = {"id": 10, "is_bot": False, "first_name": "Allowed"}
        date = int(datetime.now(timezone.utc).timestamp())
        images = image_pair()
        outgoing = []
        vision_requests = []

        async def telegram_call(method, **_kwargs):
            outgoing.append(method)
            if isinstance(method, GetFile):
                return File(file_id=method.file_id, file_unique_id=method.file_id,
                            file_path=method.file_id)
            if isinstance(method, SendMessage):
                return Message.model_validate(
                    {"message_id": 100 + len(outgoing), "date": date, "chat": chat,
                     "text": method.text}, context={"bot": bot},
                )
            if isinstance(method, AnswerInlineQuery):
                return True
            self.fail(f"Unexpected Telegram call: {type(method).__name__}")

        def vision_api(request):
            vision_requests.append(json.loads(request.content))
            return httpx.Response(200, json={
                "id": "test-vision", "object": "chat.completion", "created": 1,
                "model": "test-vision",
                "choices": [{"index": 0, "finish_reason": "stop", "message": {
                    "role": "assistant", "content": json.dumps({
                        "tags": ["животное", "animal"],
                        "description": "Кот на подоконнике смотрит на птицу",
                    }, ensure_ascii=False),
                }}],
            })

        async def feed(update_id, **event):
            update = Update.model_validate({"update_id": update_id, **event}, context={"bot": bot})
            await pictor.dp.feed_update(bot, update)

        async def photo(update_id, file_id, channel=chat):
            await feed(update_id, channel_post={
                "message_id": update_id + 10, "date": date, "chat": channel,
                "caption": "#проверка",
                "photo": [{"file_id": file_id, "file_unique_id": file_id, "width": 432, "height": 336}],
            })

        async def search(update_id, query, sender=user):
            await feed(update_id, inline_query={
                "id": str(update_id), "from": sender, "query": query, "offset": "",
            })
            return outgoing[-1]

        async def download(file_path, **_kwargs):
            return io.BytesIO(images[file_path])

        async with AsyncOpenAI(api_key="placeholder", base_url="https://vision.example/v1",
                               http_client=httpx.AsyncClient(
                                   transport=httpx.MockTransport(vision_api))) as vision:
            with (
                patch.multiple(pictor, ARCHIVE_CHANNEL_ID=chat["id"], ALLOWED_USER_IDS={10},
                               bot=bot, api_client=vision),
                patch.object(type(bot), "__call__", AsyncMock(side_effect=telegram_call)),
                patch.object(bot, "download_file", AsyncMock(side_effect=download)) as downloads,
            ):
                pictor.init_db()
                await photo(1, "first")
                await photo(2, "foreign", dict(chat, id=-1004567890))
                await photo(3, "second")
                self.assertEqual(downloads.await_count, 2)
                self.assertEqual(len(vision_requests), 2)
                statuses = [m.text for m in outgoing if isinstance(m, SendMessage)]
                self.assertEqual(len(statuses), 2)
                self.assertNotIn("возможный дубль", statuses[0].lower())
                self.assertIn("возможный дубль", statuses[1].lower())
                self.assertIn("https://t.me/c/1234567890/11", statuses[1])

                # Reopen the index as on restart; metadata and both rows persist.
                pictor.init_db()
                found = await search(4, "где кот на подоконике")
                self.assertEqual({x.photo_file_id for x in found.results}, set(images))
                denied = await search(5, "подоконник", dict(user, id=99))
                self.assertEqual(denied.results, [])
                self.assertEqual(denied.cache_time, 0)
                with sqlite3.connect("bot_images.db") as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM images").fetchone(), (2,))
