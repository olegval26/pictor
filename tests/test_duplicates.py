import io
import os
import random
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace as Record
from unittest.mock import AsyncMock, patch

from PIL import Image, ImageDraw

with patch.dict(os.environ, {"BOT_TOKEN": "123456:placeholder", "GROQ_API_KEY": "test-key"}):
    import telegram as pictor

CHANNEL = -1001234567890
OTHER_CHANNEL = -1001112223334


def scene(seed):
    rng = random.Random(seed)
    im = Image.new("RGB", (380, 300), (38, 90, 142))
    art = ImageDraw.Draw(im)
    for _ in range(42):
        x, y = rng.randrange(380) - 25, rng.randrange(300) - 25
        box = (x, y, x + rng.randrange(15, 110), y + rng.randrange(15, 100))
        color = tuple(rng.randrange(20, 240) for _ in range(3))
        (art.ellipse if rng.randrange(2) else art.rectangle)(box, fill=color)
    return im


def jpeg(im, quality=91):
    payload = io.BytesIO()
    im.save(payload, format="JPEG", quality=quality)
    return payload.getvalue()


class DuplicateHandlerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cwd = os.getcwd()
        os.chdir(tmp.name)
        self.addCleanup(os.chdir, cwd)
        pictor.init_db()
        self.media = {}

        async def download(path):
            return io.BytesIO(self.media[path])

        self.download = AsyncMock(side_effect=download)
        self.analyze = AsyncMock(return_value=Record(choices=[Record(message=Record(content="кот"))]))
        old_chat = patch.object(pictor, "ARCHIVE_CHANNEL_ID", None)
        old_bot = patch.object(pictor, "bot", Record(
            get_file=AsyncMock(side_effect=lambda path: Record(file_path=path)),
            download_file=self.download,
        ))
        old_ai = patch.object(pictor, "api_client", Record(
            chat=Record(completions=Record(create=self.analyze)),
        ))
        for item in (old_chat, old_bot, old_ai):
            item.start()
            self.addCleanup(item.stop)

    async def upload(self, file_id, data, post_id, chat_id=CHANNEL):
        self.media[file_id] = data
        msg = Record(
            photo=[Record(file_id=file_id)], caption="#manual",
            chat=Record(id=chat_id), message_id=post_id,
            reply=AsyncMock(return_value=Record(chat=Record(id=chat_id), message_id=post_id + 1)),
        )
        await pictor.handle_channel_photo(msg)
        return msg

    def rows(self):
        with sqlite3.connect("bot_images.db") as conn:
            return conn.execute(
                "SELECT file_id, tags, vision_pending FROM images ORDER BY id"
            ).fetchall()

    async def test_resize_recompression_suggests_existing_post_without_extra_download(self):
        original = scene(1)
        first = await self.upload("original", jpeg(original), 20)
        second = await self.upload("resized", jpeg(original.resize((190, 150)), 54), 25)
        self.assertNotIn("Возможный дубль", first.reply.call_args.args[0])
        self.assertIn("Возможный дубль", second.reply.call_args.args[0])
        self.assertIn("https://t.me/c/1234567890/20", second.reply.call_args.args[0])
        self.assertEqual(self.download.await_count, 2)
        self.assertEqual(self.rows(), [("original", "manual, кот", 0), ("resized", "manual, кот", 0)])

    async def test_mild_crop_suggests_duplicate_even_if_provider_fails(self):
        original = scene(2)
        await self.upload("original", jpeg(original), 20)
        self.analyze.side_effect = TimeoutError
        cropped = original.crop((19, 15, 361, 285))
        result = await self.upload("cropped", jpeg(cropped, 70), 25)
        self.assertIn("Возможный дубль", result.reply.call_args.args[0])
        self.assertIn("ИИ-теги не добавились", result.reply.call_args.args[0])
        self.assertEqual(self.rows()[-1], ("cropped", "manual", 1))

    async def test_retry_after_failed_telegram_download_can_still_suggest_duplicate(self):
        image = scene(42)
        await self.upload("original", jpeg(image), 20)
        payload = jpeg(image.resize((190, 150)), 54)
        self.download.side_effect = [OSError("download unavailable"), io.BytesIO(payload)]
        original_post = await self.upload("retried", payload, 25)
        callback = Record(
            data="retry_ai:2", answer=AsyncMock(), from_user=Record(id=1),
            message=Record(chat=original_post.chat, message_id=26,
                           reply_to_message=original_post, edit_text=AsyncMock()),
        )
        self.assertNotIn("Возможный дубль", original_post.reply.call_args.args[0])
        await pictor.handle_retry_callback(callback)
        shown = callback.message.edit_text.call_args.args[0]
        self.assertIn("ИИ-теги добавлены", shown)
        self.assertIn("https://t.me/c/1234567890/20", shown)
        self.assertEqual(self.rows()[-1], ("retried", "manual, кот", 0))

    async def test_unrelated_same_channel_and_identical_other_channel_not_suggested(self):
        original = jpeg(scene(3))
        await self.upload("original", original, 20)
        other = await self.upload("other", original, 25, OTHER_CHANNEL)
        unrelated = await self.upload("unrelated", jpeg(scene(4)), 30)
        self.assertNotIn("Возможный дубль", other.reply.call_args.args[0])
        self.assertNotIn("Возможный дубль", unrelated.reply.call_args.args[0])

    async def test_legacy_and_deleted_images_are_safe(self):
        with sqlite3.connect("bot_images.db") as conn:
            conn.execute("INSERT INTO images (file_id, tags) VALUES ('old', 'legacy')")
        await self.upload("original", jpeg(scene(5)), 20)
        with sqlite3.connect("bot_images.db") as conn:
            conn.execute("DELETE FROM images WHERE file_id = 'original'")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM image_signatures").fetchone()[0], 0)
        resulting = await self.upload("new", jpeg(scene(5)), 25)
        self.assertNotIn("Возможный дубль", resulting.reply.call_args.args[0])
        self.assertEqual(self.rows()[0], ("old", "legacy", 0))

    async def test_exact_resend_warns_but_same_update_is_not_its_own_duplicate(self):
        data = jpeg(scene(6))
        await self.upload("same", data, 20)
        repeat = await self.upload("same", data, 20)
        repost = await self.upload("same", data, 25)
        self.assertNotIn("Возможный дубль", repeat.reply.call_args.args[0])
        self.assertIn("https://t.me/c/1234567890/20", repost.reply.call_args.args[0])

    async def test_private_mode_matches_only_its_archive_and_ignores_foreign_posts(self):
        data = jpeg(scene(8))
        with patch.object(pictor, "ARCHIVE_CHANNEL_ID", CHANNEL):
            first = await self.upload("allowed", data, 20)
            foreign = await self.upload("foreign", data, 25, OTHER_CHANNEL)
            last = await self.upload("allowed-copy", data, 30)
        first.reply.assert_awaited_once()
        foreign.reply.assert_not_awaited()
        self.assertIn("https://t.me/c/1234567890/20", last.reply.call_args.args[0])
        self.assertNotIn("foreign", {r[0] for r in self.rows()})
        self.assertEqual(self.download.await_count, 2)

    async def test_oversized_fingerprint_does_not_block_archive(self):
        with patch("pictor_duplicates.MAX_PIXELS", 8):
            result = await self.upload("oversized", jpeg(scene(9)), 20)
        self.analyze.assert_awaited_once()
        self.assertNotIn("Возможный дубль", result.reply.call_args.args[0])
        with sqlite3.connect("bot_images.db") as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM image_signatures").fetchone()[0], 0)

    async def test_unreadable_image_still_reaches_provider(self):
        result = await self.upload("bad", b"not an image", 20)
        self.analyze.assert_awaited_once()
        self.assertNotIn("Возможный дубль", result.reply.call_args.args[0])
        self.assertEqual(self.rows(), [("bad", "manual, кот", 0)])


if __name__ == "__main__":
    unittest.main()
