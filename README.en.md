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
3. SQLite stores the tags and Telegram file ID, not the image itself. In any chat, type `@your_bot_username cat` and pick a result. An empty query shows the latest photos.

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

## Can I use another API?

**Yes. Groq is the default, not a requirement.** If the provider offers OpenAI-compatible `chat.completions` and accepts images via `image_url`, you can keep the Telegram and SQLite code as-is:

1. In [`telegram.py`](telegram.py), change `base_url` **in both** `AsyncOpenAI` calls in `main()` to the provider’s documented base URL (usually ending in `/v1`, without `/chat/completions`).
2. Set `MODEL_NAME` to an image-capable model ID. Put the new provider’s key in `GROQ_API_KEY` in your local `.env`: that’s the current variable name, not a restriction on which provider’s key you can use.
3. Check the image format: the bot currently sends a JPEG as a `data:image/jpeg;base64,…` URL. Adapt the request if your API doesn’t accept data URLs. Remove `extra_body={"reasoning_effort": "none"}` if the provider doesn’t support it.
4. Restart the bot and repeat the Quick Start check with one new photo and a unique tag.

If the service has its own SDK or an incompatible API, replace the model call and convert its response to a comma-separated tag list. Changing the key alone won’t work in that case.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| No reply to a photo | Is the script running? Can the bot post? Was the photo posted in the channel after startup? Old posts aren’t indexed |
| Groq error | Check your key, rate limits, and [Qwen 3.8 27B](https://console.groq.com/docs/vision) availability. If the API fails, your photo and manual tags stay in the archive. Add tags with the button; untagged photos appear in recent results |
| No inline results | Check `/setinline`, the bot username, and the channel reply with tags. Run only one process per token |
| Port 3000 is in use | The built-in health endpoint binds to `0.0.0.0:3000`. Free the port or change it in `telegram.py`; you don’t need to expose it to the internet |

## Privacy and data

- Never publish `.env`, logs, or a `bot_images.db` with real data. To migrate the index, stop the bot before copying the SQLite file. Telegram file IDs are bot-specific; switching to a new bot means indexing the photos again.
- **A private channel doesn’t make search private.** This version has no inline user allowlist: people who know the bot username can retrieve indexed photos. Don’t use it for personal or restricted content. The photos themselves are sent to Groq for analysis.

<p align="center"><sub>Built by <a href="https://github.com/olegval26">@olegval26</a> · Python · Telegram · SQLite</sub></p>
