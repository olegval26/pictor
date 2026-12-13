from aiohttp import web
import asyncio
import logging
import sqlite3
import os
import base64
import re
from html import escape
from dotenv import load_dotenv

from aiogram import Bot, Dispatcher, F
from aiogram.types import Message, InlineQuery, InlineQueryResultCachedPhoto, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
from openai import AsyncOpenAI

from aiogram.client.session.aiohttp import AiohttpSession
from aiohttp_socks import ProxyConnector
import httpx

# =====================================================================
# КОНФИГУРАЦИЯ БОТА И API
# =====================================================================
# Загрузка переменных из системного окружения
load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
PROXY_URL = os.getenv("PROXY_URL")

if not BOT_TOKEN or not GROQ_API_KEY:
    raise ValueError("Критическая ошибка: Ключи API не найдены в файле .env")

# Настройка логирования для контроля выполнения скрипта
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

# Просто объявляем переменные пустыми (создадим их внутри main)
bot = None
api_client = None

# Модель: Qwen 3.8 27B
MODEL_NAME = "qwen/qwen3.8-27b"

dp = Dispatcher()

# =====================================================================
# ОПТИМИЗИРОВАННЫЕ ПРОМПТЫ ДЛЯ ИИ
# =====================================================================
SYSTEM_PROMPT = (
"Ты — эксперт-архивариус, специализирующийся на точном тегировании изображений и мемов. "
"Твоя задача — проанализировать изображение и выдать строго нормализованные теги. "
"ПРАВИЛА, КОТОРЫЕ НЕЛЬЗЯ НАРУШАТЬ:\n"
"1. ЯЗЫК: Язык надписей должен быть сохранен, то есть они должны быть перенесены в тег один в один как на картинке. Все теги дублируй на русском и на английском, то есть для тега 'город' пропиши также тег 'city'. \n"
"2. МОРФОЛОГИЯ: Все слова должны быть существительными в именительном падеже, единственном числе "
"(например: 'кот', 'радость', 'компьютер', а не 'коты', 'радостный', 'за компьютером').\n"
"3. СТРУКТУРА: Выведи объекты на фото, эмоции/суть и весь прочитанный текст. Подбирай к выбранным тегам синонимы и также вноси их в теги, также вноси общие синонимы (например: если надпись Москва, будет уместен в том числе и тег 'город'). \n"
"Избегай мусорных слов ('картинка', 'фото', 'мем').\n"
"4. ФОРМАТ: ИСКЛЮЧИТЕЛЬНО слова или короткие фразы через запятую. Никаких точек, списков, "
"вводных фраз или пояснений. Только перечисление."
)

USER_PROMPT = "Проанализируй это изображение согласно системным правилам и выдай теги."

# =====================================================================
# БАЗА ДАННЫХ
# =====================================================================
def init_db():
    """
    Инициализирует локальную базу данных SQLite с механизмом базовой миграции.
    """
    try:
        with sqlite3.connect('bot_images.db') as conn:
            cursor = conn.cursor()
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS images (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_id TEXT UNIQUE,
                    tags TEXT,
                    chat_id INTEGER,
                    bot_message_id INTEGER
                )
            ''')
            
            # Блок миграции DDL для существующих таблиц
            try:
                cursor.execute("ALTER TABLE images ADD COLUMN chat_id INTEGER")
                cursor.execute("ALTER TABLE images ADD COLUMN bot_message_id INTEGER")
            except sqlite3.OperationalError:
                # Исключение игнорируется, если колонки уже были добавлены ранее
                pass
                
            conn.commit()
        logging.info("База данных успешно инициализирована.")
    except Exception as e:
        logging.error(f"Ошибка при инициализации базы данных: {e}")


# =====================================================================
# ОБРАБОТЧИКИ СОБЫТИЙ (ХЕНДЛЕРЫ)
# =====================================================================

def save_photo_tags(file_id, new_tags, *, create=False, expected_id=None):
    """Merge tags without replacing earlier ones or reviving a deleted row."""
    with sqlite3.connect("bot_images.db") as conn:
        conn.execute("BEGIN IMMEDIATE")
        if create:
            conn.execute(
                "INSERT INTO images (file_id, tags) VALUES (?, '') "
                "ON CONFLICT(file_id) DO NOTHING",
                (file_id,),
            )
        row = conn.execute(
            "SELECT id, tags FROM images WHERE file_id = ?", (file_id,)
        ).fetchone()
        if row is None or (expected_id is not None and row[0] != expected_id):
            return None
        row_id, stored_tags = row
        old_tags = [tag.strip() for tag in (stored_tags or "").split(",") if tag.strip()]
        combined = ", ".join(dict.fromkeys(old_tags + new_tags))
        if combined != stored_tags:
            conn.execute("UPDATE images SET tags = ? WHERE id = ?", (combined, row_id))
        return row_id, combined


async def analyze_photo(file_id):
    file_info = await bot.get_file(file_id)
    downloaded = await bot.download_file(file_info.file_path)
    photo = base64.b64encode(downloaded.read()).decode("ascii")
    response = await api_client.chat.completions.create(
        model=MODEL_NAME,
        extra_body={"reasoning_effort": "none"},
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": USER_PROMPT},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{photo}"}},
                ],
            },
        ],
    )
    content = (response.choices[0].message.content or "").lower()
    tags = [tag.strip() for tag in content.split(",") if tag.strip()]
    if not tags:
        raise ValueError("Vision service returned no tags")
    return tags


@dp.channel_post(F.photo)
async def handle_channel_photo(message: Message):
    file_id = message.photo[-1].file_id
    manual_tags = re.sub(r"[#\n,]", " ", message.caption or "").lower().split()

    try:
        # Commit before the first network call so a timeout cannot lose the photo.
        row_id, final_tags = save_photo_tags(file_id, manual_tags, create=True)
    except sqlite3.Error:
        logging.exception("Не удалось сохранить фото в SQLite")
        await message.reply("❌ Не удалось сохранить фото в архив. Проверьте базу и повторите.")
        return

    ai_tags = []
    try:
        ai_tags = await analyze_photo(file_id)
    except Exception as error:
        # Provider errors can contain details that should not be sent to a channel.
        logging.warning("Фото сохранено без новых ИИ-тегов: %s", type(error).__name__)

    if ai_tags:
        try:
            updated = save_photo_tags(file_id, ai_tags, expected_id=row_id)
        except sqlite3.Error:
            logging.exception("Не удалось сохранить ИИ-теги в SQLite")
            ai_tags = []
        else:
            if updated is None:
                return
            _, final_tags = updated

    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="➕ Дописать теги", callback_data=f"add_tags:{row_id}"),
            InlineKeyboardButton(text="✅ Завершить", callback_data=f"finish:{row_id}"),
        ],
        [InlineKeyboardButton(text="🗑 Удалить запись", callback_data=f"del_img:{row_id}")],
    ])
    if ai_tags:
        status = "✅ Изображение сохранено и проанализировано."
    else:
        status = "⚠️ Фото сохранено. ИИ-теги не добавились, но теги можно дописать вручную."
    if final_tags:
        summary = f"🏷 <b>Теги в архиве:</b> {escape(final_tags)}"
    else:
        summary = "Без тегов фото доступно в недавних: введите имя бота без запроса."

    try:
        sent_message = await message.reply(
            f"{status}\n{summary}", parse_mode="HTML", reply_markup=keyboard
        )
        with sqlite3.connect("bot_images.db") as conn:
            conn.execute(
                "UPDATE images SET chat_id = ?, bot_message_id = ? WHERE id = ?",
                (sent_message.chat.id, sent_message.message_id, row_id),
            )
    except Exception as error:
        logging.warning("Фото сохранено, но ответ в канал не записан: %s", type(error).__name__)


@dp.callback_query(F.data.startswith("add_tags:"))
async def handle_add_tags_callback(callback: CallbackQuery):
    """
    Обработчик нажатия на кнопку добавления тегов.
    Реализует паттерн Stateless-запроса через Reply-контекст.
    """
    try:
        row_id = int(callback.data.split(":")[1])
        # Формируем сообщение с внедренным состоянием (ID записи скрыт спойлером)
        prompt_text = (
            f"⏳ <b>Добавление тегов</b>\n"
            f"Ответьте (Reply) на это сообщение новыми тегами через запятую.\n"
            f"<tg-spoiler>Системный ID записи: #{row_id}</tg-spoiler>"
        )
        await callback.message.reply(prompt_text, parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        logging.error(f"Ошибка в callback добавления тегов: {e}")
        await callback.answer("Системная ошибка запроса", show_alert=True)

@dp.channel_post(F.reply_to_message & F.text)
async def handle_tag_reply(message: Message):
    """
    Обработчик текстовых ответов в канале.
    Перехватывает ручные вводы, объединяет множества тегов и обновляет БД.
    """
    replied_text = message.reply_to_message.text
    if not replied_text or "Системный ID записи: #" not in replied_text:
        return

    # Извлекаем атомарный идентификатор транзакции
    match = re.search(r'Системный ID записи: #(\d+)', replied_text)
    if not match:
        return
        
    row_id = int(match.group(1))
    new_tags_raw = message.text

    # Фаза нормализации лексем
    clean_text = re.sub(r'[#\n]', ' ', new_tags_raw).lower()
    new_tags = [tag.strip() for tag in clean_text.replace(',', ' ').split() if tag.strip()]

    if not new_tags:
        return

    try:
        with sqlite3.connect('bot_images.db') as conn:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.cursor()
            cursor.execute("SELECT tags, chat_id, bot_message_id FROM images WHERE id = ?", (row_id,))
            result = cursor.fetchone()

            if not result:
                return

            existing_tags_str, chat_id, bot_message_id = result
            existing_tags = [t.strip() for t in existing_tags_str.split(',') if t.strip()]

            # Операция объединения с сохранением порядка (алгоритмическая детерминированность)
            combined_tags = list(dict.fromkeys(existing_tags + new_tags))
            final_tags_str = ", ".join(combined_tags)

            # Синхронизация данных
            cursor.execute("UPDATE images SET tags = ? WHERE id = ?", (final_tags_str, row_id))
            conn.commit()

        # Восстановление клавиатуры
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(text="➕ Дописать теги", callback_data=f"add_tags:{row_id}"),
                InlineKeyboardButton(text="✅ Завершить", callback_data=f"finish:{row_id}")
            ],
            [InlineKeyboardButton(text="🗑 Удалить запись", callback_data=f"del_img:{row_id}")]
        ])

        new_reply_text = (
            f"✅ Теги обновлены.\n"
            f"🏷 <b>Актуальные теги:</b> {escape(final_tags_str)}"
        )

        # Мутация изначального сообщения бота с обновленными тегами
        await bot.edit_message_text(
            chat_id=chat_id,
            message_id=bot_message_id,
            text=new_reply_text,
            parse_mode="HTML",
            reply_markup=keyboard
        )

        # Очистка мусорных данных (собиратель мусора интерфейса)
        await bot.delete_message(chat_id=message.chat.id, message_id=message.reply_to_message.message_id)
        await bot.delete_message(chat_id=message.chat.id, message_id=message.message_id)

    except Exception as e:
        logging.error(f"Ошибка при обновлении тегов в БД: {e}")

@dp.callback_query(F.data.startswith("del_img:"))
async def handle_delete_callback(callback: CallbackQuery):
    """
    Обработчик нажатия на кнопку удаления.
    Извлекает ID записи из callback_data, выполняет SQL-запрос DELETE 
    и удаляет связанные сообщения из канала.
    """
    try:
        # Извлекаем ID записи из строки формата "del_img:123"
        record_id = int(callback.data.split(":")[1])
        
        with sqlite3.connect('bot_images.db') as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM images WHERE id = ?", (record_id,))
            conn.commit()
            
        logging.info(f"Запись ID {record_id} успешно удалена из БД по запросу пользователя.")
        
        # Каскадное удаление сообщений из интерфейса канала
        try:
            # 1. Удаляем оригинальное сообщение пользователя (фотографию)
            if callback.message.reply_to_message:
                await bot.delete_message(
                    chat_id=callback.message.chat.id, 
                    message_id=callback.message.reply_to_message.message_id
                )
            # 2. Удаляем собственное сообщение бота (отчет с тегами и кнопками)
            await callback.message.delete()
        except Exception as delete_error:
            # Логируем предупреждение, если сообщения уже были удалены вручную
            logging.warning(f"Некритичная ошибка при очистке интерфейса канала: {delete_error}")
        
        # Обязательный ответ на callback для скрытия индикатора загрузки
        await callback.answer("Запись и сообщения успешно удалены")

    except Exception as e:
        logging.error(f"Ошибка при удалении записи ID {callback.data}: {e}")
        await callback.answer("Произошла ошибка при удалении", show_alert=True)

@dp.callback_query(F.data.startswith("finish:"))
async def handle_finish_callback(callback: CallbackQuery):
    """
    Обработчик кнопки завершения. 
    Удаляет inline-клавиатуру, фиксируя итоговое состояние поста (Read-Only).
    """
    try:
        # Снимаем клавиатуру для предотвращения дальнейших мутаций
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.answer("Тегирование завершено. Данные зафиксированы.")
    except Exception as e:
        logging.error(f"Ошибка при фиксации поста: {e}")
        await callback.answer("Ошибка фиксации", show_alert=True)


@dp.inline_query()
async def inline_query_handler(inline_query: InlineQuery):
    """
    Обработчик инлайн-запросов для поиска фото по тегам.
    """
    query = inline_query.query.strip().lower()
    results_db = []

    try:
        with sqlite3.connect('bot_images.db') as conn:
            cursor = conn.cursor()
            
            if not query:
                cursor.execute("SELECT file_id FROM images ORDER BY id DESC LIMIT 10")
            else:
                search_pattern = f"%{query}%"
                cursor.execute(
                    "SELECT file_id FROM images WHERE tags LIKE ? ORDER BY id DESC LIMIT 50", 
                    (search_pattern,)
                )
            results_db = cursor.fetchall()
            
    except Exception as e:
        logging.error(f"Ошибка при поиске в БД: {e}")
        return

    results = [
        InlineQueryResultCachedPhoto(
            id=str(idx),
            photo_file_id=file_id
        ) for idx, (file_id,) in enumerate(results_db)
    ]

    try:
        await inline_query.answer(results, cache_time=10, is_personal=True)
    except Exception as e:
         logging.error(f"Ошибка при отправке инлайн-ответа: {e}")


# =====================================================================
# ТОЧКА ВХОДА
# =====================================================================
async def main():
    global bot, api_client
    
    if PROXY_URL:
        telegram_session = AiohttpSession(proxy=PROXY_URL)
        bot = Bot(token=BOT_TOKEN, session=telegram_session)
        
        proxy_client = httpx.AsyncClient(proxy=PROXY_URL)
        api_client = AsyncOpenAI(
            base_url="https://api.groq.com/openai/v1",
            api_key=GROQ_API_KEY,
            http_client=proxy_client
        )
    else:
        bot = Bot(token=BOT_TOKEN)
        api_client = AsyncOpenAI(
            base_url="https://api.groq.com/openai/v1",
            api_key=GROQ_API_KEY,
        )

    # === БЛОК ДЛЯ ПОДДЕРЖАНИЯ РАБОТЫ НА GLITCH ===
    async def handle_ping(request):
        return web.Response(text="Meme Bot is alive!")

    app = web.Application()
    app.router.add_get('/', handle_ping)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '0.0.0.0', 3000)
    await site.start()
    logging.info("Веб-сервер для пинга успешно запущен на порту 3000")
    # ======================================================================
    
    init_db()
    logging.info("Запуск бота...")
    
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info("Бот остановлен вручную.")

