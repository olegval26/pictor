<p align="center">
  <img src="assets/pictor-banner.svg" width="100%" alt="Pictor: A Telegram archive for memes and images" />
</p>

<p align="center">
  <a href="README.md"><img src="https://img.shields.io/badge/%D0%A0%D1%83%D1%81%D1%81%D0%BA%D0%B8%D0%B9-203552?style=flat-square" alt="Русский" /></a>
  &nbsp;
  <a href="README.en.md"><img src="https://img.shields.io/badge/English-40E0C1?style=flat-square" alt="English" /></a>
</p>

<h1 align="center">Pictor</h1>
<p align="center"><strong>A Telegram archive for memes and images</strong><br />
Post an image in a channel. Find it by tag right from a chat.</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11%2B-40E0C1?style=for-the-badge&amp;logo=python&amp;logoColor=white" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/Telegram-Bot_API-229ED9?style=for-the-badge&amp;logo=telegram&amp;logoColor=white" alt="Telegram Bot API" />
  <img src="https://img.shields.io/badge/Groq-Vision-7388FF?style=for-the-badge" alt="Groq Vision" />
  <img src="https://img.shields.io/badge/SQLite-Local_index-203552?style=for-the-badge&amp;logo=sqlite&amp;logoColor=white" alt="Local SQLite index" />
</p>

## How it works

**Channel photo → Groq tags → SQLite index → inline search**

1. Post a photo in a Telegram channel. Add your own tags in the caption if you like, for example `#cat #space`.
2. The bot sends the photo to Groq. The model suggests Russian and English tags, which the bot combines with yours.
3. SQLite stores the tags and Telegram file ID, not the image itself. In any chat, type `@your_bot_username cat` and pick a result. You can search for multiple words, such as `cat space`: the bot looks for photos that match every word across their tags. An empty query shows the latest photos.

## Quick start

**You’ll need:** Python 3.11+, Git, a Telegram test channel, and access to Telegram Bot API and Groq.

### 1. Create your bot and get your keys

- Run `/newbot` in [@BotFather](https://t.me/BotFather) and save the token. Run [`/setinline`](https://core.telegram.org/bots/inline), select the bot, and set a search placeholder.
- Add the bot as a channel admin with permission to post messages. Grant delete permission only if you want the delete button to remove the original photo post too.
- Create your own API key in the [Groq Console](https://console.groq.com/keys).

### 2. Install dependencies and fill in `.env`

On Linux and macOS, including Raspberry Pi OS:

```bash
git clone https://github.com/olegval26/pictor.git
cd pictor
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

Open `.env` in a text editor and fill in:

| Variable | Value |
| --- | --- |
| `BOT_TOKEN` | Your bot token from BotFather |
| `GROQ_API_KEY` | Your key from the Groq Console |
| `PROXY_URL` | Optional. Leave blank for a direct connection |

On Windows PowerShell, use `.\.venv\Scripts\Activate.ps1` instead of `source …` and `Copy-Item .env.example .env` to copy the template. If `python3` is unavailable, use `py -3.11` to create the environment.

### 3. Run it and try a search

```bash
python telegram.py
```

1. With the bot running, post a **new** non-sensitive image in your test channel. Send it as a photo, not a document. Add `pictortest` to the caption.
2. Wait for the bot to post its tags. In Saved Messages, type `@your_bot_username pictortest` and pick the photo. Don’t send the query as a regular message.
3. To try manual edits, click “Дописать теги” (Add tags) and reply to the bot’s prompt **in the channel itself**, not its discussion group. The bot UI is currently in Russian.

## Use another API without editing code

Groq is the default. To use a provider that offers OpenAI-compatible `chat.completions` with image input via `image_url`, set these options in your local `.env`:

```dotenv
PICTOR_API_BASE_URL=https://example.com/v1
PICTOR_API_KEY=your-provider-key
PICTOR_VISION_MODEL=your-vision-model
```

Replace the example URL, key, and model ID with your provider’s values. Use the **base URL**, without `/chat/completions`. Pictor never falls back to the Groq key for a custom URL. Leave `PICTOR_REASONING_EFFORT` unset unless your provider calls for it. APIs with a different request format still require adapting [`telegram.py`](telegram.py). The selected provider receives photos for analysis.

## Description search and similar photos

- **Search:** after successful analysis, the bot saves a short description alongside tags. For example, `где кот на подоконике` (“where is the cat on the windowsill”, with a typo) can match a Russian description of a cat on a windowsill, even without those tags. Exact tag matches come first, followed by description and typo-tolerant matches among recent entries. The search query itself is not sent to an AI provider.
- **Possible duplicates:** when a new photo resembles a recent one in the same channel, the bot links to the earlier post. Resizing, recompression and minor cropping can still match. The bot never deletes or merges either entry automatically.
- Older entries stay searchable by their saved tags. The bot does not download and reanalyze the archive in bulk: descriptions and similarity fingerprints are added as photos are processed.

## Optional internet lookup

Both features are **off by default** and require a [private archive](#private-archive). In the local `.env`, add only the keys for providers you want to use:

| Setting | What it does |
| --- | --- |
| `PICTOR_BRAVE_API_KEY` | [Brave Search API](https://api-dashboard.search.brave.com/documentation/services/web-search). After saving a photo, Pictor can look for short public text clues such as a title, caption or logo. It does not send the photo, the uploader's caption, or inline Telegram search queries to Brave. The model checks excerpts from at least two different sites. Corroborated tags are indexed and their links are available through **Sources**. |
| `PICTOR_TINEYE_API_KEY` | [TinEye API](https://help.tineye.com/article/169-purchasing-search-bundles). **Find by image** asks for confirmation before sending a copy to TinEye. It links to possible copies but does not infer a person's name from visual similarity or automatically tag a reverse match. |

An artist or author can become a tag when both excerpts explicitly credit them for the work identified by textual clues. Visual resemblance alone never establishes someone’s name.

Keep automatic lookup off for sensitive photos: clue filtering cannot guarantee all private details are excluded. API calls may incur charges. Missing keys, timeouts and ambiguous results do not interrupt ordinary photo saving and analysis. Pictor does not send the old archive in bulk.

## Private archive

For an archive that isn’t meant for everyone, set **both** variables in `.env`, using your own numeric IDs:

```dotenv
PICTOR_ARCHIVE_CHANNEL_ID=-1001234567890
PICTOR_ALLOWED_USER_IDS=123456789,987654321
```

Pictor will index photos from this channel only. Only the listed users can search or use the buttons. The bot refuses to start if you set only one variable. Existing rows from other channels, or with no recorded channel, won’t appear in results. This does not revoke access to previously shared photos.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| No reply to a photo | Is the script running? Can the bot post? Was the photo posted after the bot joined the channel? Restarts keep pending Telegram updates but do not backfill channel history |
| Groq error | Check your key, rate limits, and [Qwen 3.8 27B](https://console.groq.com/docs/vision) availability. If the API fails, your photo and manual tags stay in the archive. Use the retry button (“Повторить ИИ-теги”) or add tags manually. Untagged photos appear in recent results |
| No inline results | Check `/setinline`, the bot username, and the channel reply with tags. Run only one process per token |
| Port 3000 is in use | The built-in health endpoint binds to `0.0.0.0:3000`. Free the port or change it in `telegram.py`; you don’t need to expose it to the internet |

## Privacy and data

- Without private mode, anyone who knows the bot username can search the archive.
- Never publish `.env`, logs, or a `bot_images.db` with real data. To migrate the index, stop the bot before copying the SQLite file. Telegram file IDs are bot-specific; switching to a new bot means indexing the photos again.

## Upgrading an existing bot

From the bot's working directory, run `python backup_archive.py ~/pictor-before-upgrade.sqlite`. This creates a checked SQLite snapshot including committed WAL changes, without stopping the bot. Use `--source /path/to/bot_images.db` for a different source. Existing backup files are never overwritten. Keep a separate copy of `.env` and do not commit either copy. Stop the bot before upgrading, then launch the new version from the same directory to add missing columns automatically. Check an existing tag and upload a test photo. To roll back, stop the bot, restore the previous code, and replace the whole SQLite index with the backup. Do not leave `-wal` or `-shm` files from another version beside the restored database.

## Running the tests

After installing the dependencies, run the tests without real API keys, a Telegram channel, or Groq:

```bash
python -m unittest discover -s tests -v
```

<p align="center"><sub>Built by <a href="https://github.com/olegval26">@olegval26</a> · Python · Telegram · SQLite</sub></p>
