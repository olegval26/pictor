"""Offline flow through the real aiogram dispatcher and a persistent SQLite file."""
from datetime import datetime, timezone
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from aiogram import Bot
from aiogram.methods import AnswerCallbackQuery, AnswerInlineQuery, EditMessageText, SendMessage
from aiogram.types import Message, Update

with patch.dict(os.environ, {"BOT_TOKEN": "123456:placeholder", "GROQ_API_KEY": "test-key"}):
    import telegram as pictor


class ArchiveFlowTest(unittest.IsolatedAsyncioTestCase):
    async def test_upload_failed_analysis_restart_retry_and_search(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cwd = os.getcwd()
        os.chdir(tmp.name)
        self.addCleanup(os.chdir, cwd)
        bot = Bot(token="123456:placeholder")
        self.addAsyncCleanup(bot.session.close)
        chat = {"id": -100123, "type": "channel", "title": "Synthetic archive"}
        operator = {"id": 10, "is_bot": False, "first_name": "Operator"}
        date = int(datetime.now(timezone.utc).timestamp())
        photo = {"message_id": 12, "date": date, "chat": chat, "caption": "#орбита",
                 "photo": [{"file_id": "sample-file", "file_unique_id": "unique",
                            "width": 1, "height": 1}]}

        async def telegram_api(method, **_kwargs):
            if isinstance(method, SendMessage):
                return Message.model_validate(
                    {"message_id": 13, "date": date, "chat": chat, "text": method.text},
                    context={"bot": bot},
                )
            if isinstance(method, (AnswerInlineQuery, AnswerCallbackQuery, EditMessageText)):
                return True
            self.fail(f"Unexpected Telegram call: {type(method).__name__}")

        async def feed(update_id, **event):
            update = Update.model_validate({"update_id": update_id, **event}, context={"bot": bot})
            await pictor.dp.feed_update(bot, update)

        async def search(update_id, query):
            await feed(update_id, inline_query={"id": str(update_id), "from": operator,
                                                "query": query, "offset": ""})
            return outgoing.call_args.args[0]

        with (
            patch.multiple(pictor, ARCHIVE_CHANNEL_ID=chat["id"], ALLOWED_USER_IDS={10}),
            patch.object(type(bot), "__call__", AsyncMock(side_effect=telegram_api)) as outgoing,
            patch.object(pictor, "analyze_photo", AsyncMock(side_effect=[TimeoutError(), TimeoutError(), TimeoutError(), ["space"]])),
        ):
            pictor.init_db()
            await feed(1, channel_post=photo)
            reply = outgoing.call_args.args[0]
            self.assertIsInstance(reply, SendMessage)
            retry = next(button.callback_data for row in reply.reply_markup.inline_keyboard
                         for button in row if button.callback_data.startswith("retry_ai:"))
            # Reopen and migrate the same DB again, as on restart. The callback
            # carries only a record ID; receipt linkage is loaded from SQLite.
            pictor.init_db()
            manual = await search(2, "орбита")
            self.assertEqual([x.photo_file_id for x in manual.results], ["sample-file"])
            def retry_event(attempt, displayed):
                return {
                    "id": f"retry-{attempt}", "from": operator,
                    "chat_instance": "synthetic", "data": retry,
                    "message": {"message_id": 13, "date": date, "chat": chat, "text": displayed},
                }

            for attempt in (3, 4):
                await feed(attempt, callback_query=retry_event(attempt, reply.text))
            # The original archive status is the only warning, even after
            # successive failures. The same row can still be retried.
            self.assertEqual(sum(isinstance(call.args[0], SendMessage)
                                 for call in outgoing.call_args_list), 1)
            self.assertIn("ИИ-теги не добавились", reply.text)
            await feed(5, callback_query=retry_event(5, reply.text))
            edited = outgoing.call_args.args[0]
            self.assertIsInstance(edited, EditMessageText)
            self.assertEqual(edited.message_id, 13)
            self.assertNotIn("не добавились", edited.text)
            self.assertIn("ИИ-теги добавлены", edited.text)
            self.assertNotIn("retry_ai:", str(edited.reply_markup))
            merged = await search(6, "space орбита")
            self.assertEqual([x.photo_file_id for x in merged.results], ["sample-file"])
