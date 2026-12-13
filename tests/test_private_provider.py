import json
import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace as Record
from unittest.mock import AsyncMock, patch

import httpx
from openai import AsyncOpenAI

from pictor_config import GROQ_BASE_URL, GROQ_MODEL, load_settings

with patch.dict(os.environ, {"BOT_TOKEN": "123456:placeholder", "GROQ_API_KEY": "test-key"}):
    import telegram as pictor


ENV = {"BOT_TOKEN": "123456:placeholder", "GROQ_API_KEY": "not-a-real-groq-key"}
PRIVATE = {"PICTOR_ARCHIVE_CHANNEL_ID": "-100123", "PICTOR_ALLOWED_USER_IDS": "10, 20"}
CUSTOM = {
    "PICTOR_API_BASE_URL": "https://provider.example/v1/",
    "PICTOR_API_KEY": "fictional-provider-key",
    "PICTOR_VISION_MODEL": "custom-vision",
}


class SettingsTests(unittest.TestCase):
    def test_existing_env_uses_groq_defaults(self):
        default = load_settings(ENV)
        self.assertEqual((default.api_base_url, default.model), (GROQ_BASE_URL, GROQ_MODEL))
        self.assertEqual(default.reasoning_effort, "none")
        self.assertIsNone(default.archive_channel_id)

    def test_custom_uses_own_key_and_omits_provider_specific_options(self):
        custom = load_settings(ENV | CUSTOM)
        self.assertEqual(custom.api_base_url, "https://provider.example/v1")
        self.assertEqual(custom.api_key, CUSTOM["PICTOR_API_KEY"])
        self.assertIsNone(custom.reasoning_effort)

    def test_custom_url_cannot_use_groq_key_fallback(self):
        with self.assertRaisesRegex(ValueError, "PICTOR_API_KEY"):
            load_settings(ENV | CUSTOM | {"PICTOR_API_KEY": ""})

    def test_local_provider_and_explicit_reasoning(self):
        settings = load_settings(ENV | CUSTOM | {
            "PICTOR_API_BASE_URL": "http://127.0.0.1:8000/v1",
            "PICTOR_REASONING_EFFORT": "low",
        })
        self.assertEqual(settings.reasoning_effort, "low")

    def test_reject_insecure_and_invalid_provider_urls(self):
        for url in (
            "http://provider.example/v1", "https://name:secret@provider.example/v1",
            "https://provider.example/v1/chat/completions", "https://provider.example/v1?x=y",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                load_settings(ENV | CUSTOM | {"PICTOR_API_BASE_URL": url})

    def test_partial_or_invalid_private_settings_fail_closed(self):
        for private_override in (
            {"PICTOR_ARCHIVE_CHANNEL_ID": ""},
            {"PICTOR_ALLOWED_USER_IDS": ""},
            {"PICTOR_ALLOWED_USER_IDS": "10,-20"},
            {"PICTOR_ALLOWED_USER_IDS": "10,"},
            {"PICTOR_ARCHIVE_CHANNEL_ID": "100123"},
        ):
            with self.subTest(env=private_override), self.assertRaises(ValueError):
                load_settings(ENV | PRIVATE | private_override)


class PrivateArchiveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cwd = os.getcwd()
        os.chdir(temp.name)
        self.addCleanup(os.chdir, cwd)
        pictor.init_db()
        config = load_settings(ENV | PRIVATE)
        self.enterContext(patch.object(pictor, "ARCHIVE_CHANNEL_ID", config.archive_channel_id))
        self.enterContext(patch.object(pictor, "ALLOWED_USER_IDS", config.allowed_user_ids))

    def insert_examples(self):
        with sqlite3.connect("bot_images.db") as db:
            db.executemany(
                "INSERT INTO images (file_id, tags, chat_id) VALUES (?, ?, ?)",
                [("wanted", "cat", -100123), ("other", "cat", -100234), ("unknown", "cat", None)],
            )

    async def find(self, user_id, query):
        msg = Record(from_user=Record(id=user_id), query=query, answer=AsyncMock())
        await pictor.inline_query_handler(msg)
        call = msg.answer.call_args
        self.assertEqual(call.kwargs, {"cache_time": 0, "is_personal": True})
        return [r.photo_file_id for r in call.args[0]]

    async def test_unlisted_user_is_rejected_before_accessing_sqlite(self):
        self.insert_examples()
        with patch.object(pictor.sqlite3, "connect", side_effect=AssertionError):
            self.assertEqual(await self.find(99, "cat"), [])

    async def test_listed_users_only_receive_records_from_selected_channel(self):
        self.insert_examples()
        for query in ("", "cat"):
            self.assertEqual(await self.find(10, query), ["wanted"])
            self.assertEqual(await self.find(20, query), ["wanted"])

    async def test_foreign_channel_photo_is_not_indexed_or_sent_to_provider(self):
        analyze = AsyncMock()
        with patch.object(pictor, "analyze_photo", analyze):
            msg = Record(chat=Record(id=-100234), reply=AsyncMock())
            await pictor.handle_channel_photo(msg)
        msg.reply.assert_not_awaited()
        analyze.assert_not_awaited()

    async def test_private_photo_is_available_even_if_groq_fails(self):
        analyze = AsyncMock(side_effect=TimeoutError)
        with patch.object(pictor, "analyze_photo", analyze):
            msg = Record(
                photo=[Record(file_id="photo")], caption="cat", chat=Record(id=-100123),
                reply=AsyncMock(return_value=Record(chat=Record(id=-100123), message_id=10)),
            )
            await pictor.handle_channel_photo(msg)
        self.assertEqual(await self.find(10, "cat"), ["photo"])
        self.assertEqual(await self.find(99, "cat"), [])

    async def test_unlisted_user_and_foreign_chat_cannot_use_buttons(self):
        for handler in (
            pictor.handle_add_tags_callback, pictor.handle_finish_callback, pictor.handle_delete_callback,
            pictor.handle_retry_callback,
        ):
            for user, chat in ((99, -100123), (10, -100234)):
                with self.subTest(handler=handler.__name__, user=user, chat=chat):
                    msg = Record(
                        from_user=Record(id=user), message=Record(chat=Record(id=chat)), answer=AsyncMock(),
                    )
                    await handler(msg)
                    self.assertTrue(msg.answer.call_args.kwargs["show_alert"])

    async def test_listed_user_can_use_button_in_archive(self):
        reply = AsyncMock()
        callback = Record(
            from_user=Record(id=10), message=Record(chat=Record(id=-100123), reply=reply),
            data="add_tags:1", answer=AsyncMock(),
        )
        await pictor.handle_add_tags_callback(callback)
        reply.assert_awaited_once()

    async def test_delete_is_scoped_to_archive_even_for_listed_user(self):
        self.insert_examples()
        callback = Record(
            from_user=Record(id=10), message=Record(chat=Record(id=-100123)), data="del_img:2",
            answer=AsyncMock(),
        )
        await pictor.handle_delete_callback(callback)
        self.assertTrue(callback.answer.call_args.kwargs["show_alert"])
        with sqlite3.connect("bot_images.db") as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM images").fetchone()[0], 3)


class ProviderRequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_custom_provider_receives_image_and_not_groq_specific_field(self):
        import io

        config = load_settings(ENV | CUSTOM)

        async def route(request):
            payload = json.loads(request.content)
            self.assertEqual(request.url, "https://provider.example/v1/chat/completions")
            self.assertEqual(request.headers["Authorization"], "Bearer fictional-provider-key")
            self.assertEqual(payload["model"], "custom-vision")
            self.assertNotIn("reasoning_effort", payload)
            self.assertIn("data:image/jpeg;base64,", payload["messages"][1]["content"][1]["image_url"]["url"])
            return httpx.Response(200, json={"choices": [{"message": {"content": "cat, кот"}}]})

        async with AsyncOpenAI(
            api_key=config.api_key, base_url=config.api_base_url,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(route)),
        ) as client:
            bot = Record(
                get_file=AsyncMock(return_value=Record(file_path="test.jpg")),
                download_file=AsyncMock(return_value=io.BytesIO(b"image")),
            )
            with patch.object(pictor, "settings", config), patch.object(pictor, "MODEL_NAME", config.model), \
                    patch.object(pictor, "api_client", client), patch.object(pictor, "bot", bot):
                self.assertEqual(await pictor.analyze_photo("test-photo"), ["cat", "кот"])
