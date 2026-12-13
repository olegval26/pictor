import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace as Record
from unittest.mock import AsyncMock, Mock, patch

from aiogram import Bot
from aiogram.types import Update

from pictor_config import load_settings

DEFAULT = {"BOT_TOKEN": "123456:placeholder", "GROQ_API_KEY": "test-key"}
with patch.dict(os.environ, DEFAULT):
    import telegram as pictor


class StartupTests(unittest.IsolatedAsyncioTestCase):
    async def test_main_keeps_pending_telegram_updates_and_creates_database(self):
        with tempfile.TemporaryDirectory() as temp:
            cwd = os.getcwd()
            os.chdir(temp)
            try:
                fake_bot = Record(delete_webhook=AsyncMock())
                fake_runner = Record(setup=AsyncMock())
                fake_site = Record(start=AsyncMock())
                config = load_settings(DEFAULT)
                poll = AsyncMock()
                with (
                    patch.object(pictor, "settings", config),
                    patch.object(pictor, "Bot", return_value=fake_bot),
                    patch.object(pictor, "PROXY_URL", None),
                    patch.object(pictor, "AsyncOpenAI", Mock()) as factory,
                    patch.object(pictor.web, "AppRunner", return_value=fake_runner),
                    patch.object(pictor.web, "TCPSite", return_value=fake_site),
                    patch.object(pictor.dp, "start_polling", poll),
                ):
                    await pictor.main()
                factory.assert_called_once_with(base_url=config.api_base_url, api_key=config.api_key)
                fake_site.start.assert_awaited_once()
                fake_bot.delete_webhook.assert_awaited_once_with(drop_pending_updates=False)
                poll.assert_awaited_once_with(fake_bot)
                with sqlite3.connect("bot_images.db") as db:
                    self.assertEqual(db.execute("PRAGMA quick_check").fetchone(), ("ok",))
                    self.assertIn("vision_pending", {r[1] for r in db.execute("PRAGMA table_info(images)")})
            finally:
                os.chdir(cwd)

    async def test_database_failure_stops_startup_before_polling_or_liveness(self):
        with (
            patch.object(pictor, "init_db", side_effect=sqlite3.OperationalError),
            patch.object(pictor, "Bot") as bot_factory,
            patch.object(pictor.web, "AppRunner") as health_runner,
            patch.object(pictor.dp, "start_polling", AsyncMock()) as poll,
        ):
            with self.assertRaises(sqlite3.OperationalError):
                await pictor.main()
        bot_factory.assert_not_called()
        health_runner.assert_not_called()
        poll.assert_not_awaited()

    async def test_real_dispatcher_routes_private_inline_request_without_network(self):
        # The real aiogram parser/dispatcher handles the update; outbound HTTP is a mock.
        config = load_settings(DEFAULT | {
            "PICTOR_ARCHIVE_CHANNEL_ID": "-100123",
            "PICTOR_ALLOWED_USER_IDS": "10",
        })
        bot = Bot(token="123456:placeholder")
        try:
            update = Update.model_validate({
                "update_id": 1,
                "inline_query": {
                    "id": "test", "from": {"id": 99, "is_bot": False, "first_name": "Test"},
                    "query": "secret", "offset": "",
                },
            }, context={"bot": bot})
            outgoing = AsyncMock(return_value=True)
            with (
                patch.object(pictor, "ARCHIVE_CHANNEL_ID", config.archive_channel_id),
                patch.object(pictor, "ALLOWED_USER_IDS", config.allowed_user_ids),
                patch.object(type(bot), "__call__", outgoing),
            ):
                await pictor.dp.feed_update(bot, update)
            method = outgoing.call_args.args[0]
            self.assertEqual(method.inline_query_id, "test")
            self.assertEqual(method.results, [])
            self.assertEqual(method.cache_time, 0)
        finally:
            await bot.session.close()
