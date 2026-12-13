import io
import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace as Record
from unittest.mock import AsyncMock, patch

# Import handlers without real credentials. The bot is never started.
with patch.dict(os.environ, {"BOT_TOKEN": "123456:placeholder", "GROQ_API_KEY": "test-key"}):
    import telegram as pictor


def vision_response(text):
    return Record(choices=[Record(message=Record(content=text))])


class PhotoIndexTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cwd = os.getcwd()
        os.chdir(temp.name)
        self.addCleanup(os.chdir, cwd)
        pictor.init_db()

        self.create = AsyncMock(return_value=vision_response("cat, кот"))
        self.bot = Record(
            get_file=AsyncMock(return_value=Record(file_path="photo.jpg")),
            download_file=AsyncMock(return_value=io.BytesIO(b"fake jpeg")),
            edit_message_text=AsyncMock(),
            delete_message=AsyncMock(),
        )
        self.addCleanup(patch.stopall)
        patch.object(pictor, "bot", self.bot).start()
        patch.object(
            pictor, "api_client", Record(chat=Record(completions=Record(create=self.create)))
        ).start()

    def photo(self, caption="#pictortest"):
        return Record(
            photo=[Record(file_id="photo-id")],
            caption=caption,
            reply=AsyncMock(return_value=Record(chat=Record(id=-100123), message_id=10)),
        )

    def rows(self):
        with sqlite3.connect("bot_images.db") as db:
            return db.execute("SELECT id, tags, chat_id, bot_message_id FROM images").fetchall()

    async def find(self, query):
        request = Record(query=query, answer=AsyncMock())
        await pictor.inline_query_handler(request)
        return request.answer.call_args.args[0]

    async def test_success_merges_tags_and_search_finds_photo(self):
        msg = self.photo("#pictortest #cat")
        await pictor.handle_channel_photo(msg)
        self.assertEqual(self.rows(), [(1, "pictortest, cat, кот", -100123, 10)])
        self.assertEqual((await self.find("кот"))[0].photo_file_id, "photo-id")
        self.assertEqual(self.create.call_args.kwargs["model"], pictor.MODEL_NAME)

    async def test_timeout_preserves_tags_before_calling_provider(self):
        async def fail(**_kwargs):
            self.assertEqual(self.rows(), [(1, "pictortest", None, None)])
            raise TimeoutError("private upstream error")

        self.create.side_effect = fail
        msg = self.photo()
        await pictor.handle_channel_photo(msg)
        self.assertEqual(self.rows(), [(1, "pictortest", -100123, 10)])
        self.assertEqual((await self.find("pictortest"))[0].photo_file_id, "photo-id")
        self.assertIn("Фото сохранено", msg.reply.call_args.args[0])
        self.assertNotIn("private upstream error", msg.reply.call_args.args[0])
        self.assertEqual(
            msg.reply.call_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data,
            "add_tags:1",
        )

    async def test_download_failure_keeps_untagged_photo_in_recent_results(self):
        self.bot.download_file.side_effect = OSError("download failed")
        msg = self.photo(None)
        await pictor.handle_channel_photo(msg)
        self.create.assert_not_awaited()
        self.assertEqual(self.rows(), [(1, "", -100123, 10)])
        self.assertEqual((await self.find(""))[0].photo_file_id, "photo-id")

    async def test_processing_same_file_id_again_keeps_old_tags_once(self):
        self.create.side_effect = [TimeoutError(), vision_response("new, cat")]
        await pictor.handle_channel_photo(self.photo("old #cat"))
        await pictor.handle_channel_photo(self.photo("second, old"))
        self.assertEqual(self.rows(), [(1, "old, cat, second, new", -100123, 10)])

    async def test_blank_model_response_allows_manual_follow_up(self):
        self.create.return_value = vision_response(None)
        msg = self.photo("old")
        await pictor.handle_channel_photo(msg)
        reply = Record(
            text="#new, old",
            message_id=13,
            chat=Record(id=-100123),
            reply_to_message=Record(text="Системный ID записи: #1", message_id=12),
        )
        await pictor.handle_tag_reply(reply)
        self.assertEqual(self.rows(), [(1, "old, new", -100123, 10)])
        self.bot.edit_message_text.assert_awaited_once()

    async def test_html_in_tags_is_displayed_as_text(self):
        self.create.return_value = vision_response("<ai>")
        msg = self.photo("<manual>")
        await pictor.handle_channel_photo(msg)
        self.assertIn("&lt;manual&gt;, &lt;ai&gt;", msg.reply.call_args.args[0])
        self.assertEqual((await self.find("<manual>"))[0].photo_file_id, "photo-id")

    async def test_telegram_reply_failure_does_not_remove_saved_photo(self):
        msg = self.photo()
        msg.reply.side_effect = RuntimeError("chat unreachable")
        await pictor.handle_channel_photo(msg)
        self.assertEqual(self.rows(), [(1, "pictortest, cat, кот", None, None)])

    async def test_ai_response_does_not_restore_deleted_photo(self):
        async def delete_while_waiting(**_kwargs):
            with sqlite3.connect("bot_images.db") as db:
                db.execute("DELETE FROM images")
            return vision_response("cat")

        self.create.side_effect = delete_while_waiting
        msg = self.photo()
        await pictor.handle_channel_photo(msg)
        self.assertEqual(self.rows(), [])
        msg.reply.assert_not_awaited()

    async def test_database_failure_does_not_report_saved_photo(self):
        with patch.object(pictor, "save_photo_tags", side_effect=sqlite3.OperationalError):
            msg = self.photo()
            await pictor.handle_channel_photo(msg)
        self.create.assert_not_awaited()
        self.assertIn("Не удалось сохранить", msg.reply.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
