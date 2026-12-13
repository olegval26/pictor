import asyncio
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

    async def test_long_tags_are_truncated_only_in_telegram_not_sqlite(self):
        full = "😀" * 2500 + "<tail-marker>"
        self.create.return_value = vision_response(full)
        msg = self.photo()
        await pictor.handle_channel_photo(msg)
        self.assertIn(full, self.rows()[0][1])
        self.assertEqual((await self.find("<tail-marker>"))[0].photo_file_id, "photo-id")
        shown = msg.reply.call_args.args[0]
        self.assertLess(len(shown.encode("utf-16-le")) // 2, 4096)
        self.assertIn("…", shown)
        self.assertNotIn("tail-marker", shown)
        self.assertIsNotNone(msg.reply.call_args.kwargs["reply_markup"])

    async def test_stalled_vision_is_cancelled_and_retry_remains_available(self):
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def stall(**_kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        self.create.side_effect = stall
        msg = self.photo()
        with patch.object(pictor, "PHOTO_ANALYSIS_TIMEOUT", 0.02, create=True):
            await asyncio.wait_for(pictor.handle_channel_photo(msg), timeout=1)
        self.assertTrue(started.is_set())
        self.assertTrue(cancelled.is_set())
        self.assertEqual(self.rows()[0][1], "pictortest")
        buttons = msg.reply.call_args.kwargs["reply_markup"].inline_keyboard
        self.assertTrue(any(x.callback_data == "retry_ai:1" for row in buttons for x in row))

    async def test_database_failure_does_not_report_saved_photo(self):
        with patch.object(pictor, "save_photo_tags", side_effect=sqlite3.OperationalError):
            msg = self.photo()
            await pictor.handle_channel_photo(msg)
        self.create.assert_not_awaited()
        self.assertIn("Не удалось сохранить", msg.reply.call_args.args[0])


    async def test_search_matches_multiple_words_across_tags_in_any_order(self):
        with sqlite3.connect("bot_images.db") as db:
            db.executemany("INSERT INTO images (file_id, tags) VALUES (?, ?)", [
                ("both", "cat, space"),
                ("one", "cat, garden"),
            ])
        self.assertEqual([x.photo_file_id for x in await self.find("SPACE cat")], ["both"])
        self.assertEqual(await self.find("cat missing"), [])

    async def test_search_treats_wildcards_literally(self):
        with sqlite3.connect("bot_images.db") as db:
            db.executemany("INSERT INTO images (file_id, tags) VALUES (?, ?)", [
                ("escaped", "100%, a_b, slash\\tag"),
                ("ordinary", "100, axb, slash-tag"),
            ])
        for term in ("100%", "a_b", "slash\\tag"):
            self.assertEqual([x.photo_file_id for x in await self.find(term)], ["escaped"])

    def callback(self, *, chat_id=-100123, message_id=10):
        return Record(
            data="retry_ai:1", answer=AsyncMock(), from_user=Record(id=123),
            message=Record(
                chat=Record(id=chat_id), message_id=message_id, edit_text=AsyncMock(),
                reply=AsyncMock(),
            ),
        )

    def pending(self):
        with sqlite3.connect("bot_images.db") as db:
            return db.execute("SELECT vision_pending FROM images").fetchone()[0]

    async def test_retry_after_failure_updates_same_row_and_removes_button(self):
        self.create.side_effect = [TimeoutError(), vision_response("cat, sunflower")]
        photo = self.photo("cat")
        await pictor.handle_channel_photo(photo)
        self.assertEqual(self.pending(), 1)
        self.assertTrue(any(
            b.callback_data == "retry_ai:1"
            for row in photo.reply.call_args.kwargs["reply_markup"].inline_keyboard for b in row
        ))
        callback = self.callback()
        await pictor.handle_retry_callback(callback)
        self.assertEqual(self.rows(), [(1, "cat, sunflower", -100123, 10)])
        self.assertEqual(self.pending(), 0)
        edited = callback.message.edit_text.call_args.kwargs["reply_markup"].inline_keyboard
        self.assertFalse(any(b.callback_data.startswith("retry_ai:") for row in edited for b in row))

    async def test_failed_retry_keeps_pending_and_deduplicates_concurrent_retries(self):
        self.create.side_effect = TimeoutError
        await pictor.handle_channel_photo(self.photo("cat"))
        entered, release = asyncio.Event(), asyncio.Event()

        async def fail_later(_):
            entered.set()
            await release.wait()
            raise TimeoutError

        with patch.object(pictor, "analyze_photo", side_effect=fail_later) as analyze:
            callback = self.callback()
            task = asyncio.create_task(pictor.handle_retry_callback(callback))
            try:
                await asyncio.wait_for(entered.wait(), 1)
                duplicate = self.callback()
                await pictor.handle_retry_callback(duplicate)
                self.assertIn("уже выполняется", duplicate.answer.call_args.args[0])
            finally:
                release.set()
                await task
            analyze.assert_awaited_once()
        self.assertEqual(self.pending(), 1)
        self.assertEqual(self.rows()[0][1], "cat")
        callback.message.edit_text.assert_not_awaited()

    async def test_retry_button_from_another_chat_or_message_does_not_call_ai(self):
        self.create.side_effect = TimeoutError
        await pictor.handle_channel_photo(self.photo())
        self.create.reset_mock()
        for callback in (self.callback(chat_id=-100876), self.callback(message_id=11)):
            await pictor.handle_retry_callback(callback)
            self.assertTrue(callback.answer.call_args.kwargs["show_alert"])
        self.create.assert_not_awaited()

    async def test_manual_tags_added_while_retry_is_running_are_preserved(self):
        self.create.side_effect = TimeoutError
        await pictor.handle_channel_photo(self.photo("cat"))

        async def tag_while_waiting(_):
            await pictor.handle_tag_reply(Record(
                text="#manual", message_id=13, chat=Record(id=-100123),
                reply_to_message=Record(text="Системный ID записи: #1", message_id=12),
            ))
            return ["auto"]

        with patch.object(pictor, "analyze_photo", side_effect=tag_while_waiting):
            await pictor.handle_retry_callback(self.callback())
        self.assertEqual(self.rows()[0][1], "cat, manual, auto")
        self.assertEqual(self.pending(), 0)

    def test_existing_database_migration_is_idempotent_and_preserves_rows(self):
        with sqlite3.connect("bot_images.db") as db:
            db.execute("DROP TABLE images")
            db.execute("CREATE TABLE images (id INTEGER PRIMARY KEY, file_id TEXT UNIQUE, tags TEXT, chat_id INTEGER)")
            db.execute("INSERT INTO images VALUES (8, 'old-file', 'old-tag', -100123)")
        pictor.init_db()
        pictor.init_db()
        self.assertEqual(self.rows(), [(8, "old-tag", -100123, None)])
        self.assertEqual(self.pending(), 0)


if __name__ == "__main__":
    unittest.main()
