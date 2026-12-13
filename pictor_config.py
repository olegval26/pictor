"""Environment settings for the vision provider and optional private archive."""
from dataclasses import dataclass
from urllib.parse import urlsplit


GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GROQ_MODEL = "qwen/qwen3.8-27b"


@dataclass(frozen=True)
class Settings:
    bot_token: str
    api_key: str
    api_base_url: str
    model: str
    reasoning_effort: str | None
    proxy_url: str | None
    archive_channel_id: int | None
    allowed_user_ids: frozenset[int]
    brave_key: str | None = None
    tineye_key: str | None = None


def load_settings(env):
    def get(name):
        return env.get(name, "").strip()

    bot_token = get("BOT_TOKEN")
    if not bot_token:
        raise ValueError("Set BOT_TOKEN before starting Pictor")

    base_url = get("PICTOR_API_BASE_URL").rstrip("/") or GROQ_BASE_URL
    try:
        url = urlsplit(base_url)
        host = url.hostname
        port = url.port
    except ValueError:
        raise ValueError("Invalid PICTOR_API_BASE_URL") from None
    loopback = host in {"localhost", "127.0.0.1", "::1"}
    if (
        not host or url.username is not None or url.password is not None
        or url.query or url.fragment or port == 0 or any(c.isspace() for c in base_url)
        or url.path.rstrip("/").endswith("/chat/completions")
        or not (url.scheme == "https" or (url.scheme == "http" and loopback))
    ):
        raise ValueError("Use a base HTTPS URL (HTTP allowed only on loopback), without credentials or /chat/completions")

    is_default_endpoint = base_url == GROQ_BASE_URL
    api_key = get("PICTOR_API_KEY") or (get("GROQ_API_KEY") if is_default_endpoint else "")
    model = get("PICTOR_VISION_MODEL") or (GROQ_MODEL if is_default_endpoint else "")
    if not api_key or not model:
        raise ValueError("Set PICTOR_API_KEY and PICTOR_VISION_MODEL for custom providers, or GROQ_API_KEY for the default")
    if "PICTOR_REASONING_EFFORT" in env:
        reasoning_effort = get("PICTOR_REASONING_EFFORT") or None
    else:
        reasoning_effort = "none" if is_default_endpoint and model == GROQ_MODEL else None

    channel = get("PICTOR_ARCHIVE_CHANNEL_ID")
    users = get("PICTOR_ALLOWED_USER_IDS")
    if bool(channel) != bool(users):
        raise ValueError("Set both PICTOR_ARCHIVE_CHANNEL_ID and PICTOR_ALLOWED_USER_IDS for private mode")

    archive_channel = None
    allowed_users = frozenset()
    if channel:
        try:
            archive_channel = int(channel)
            allowed_users = frozenset(int(value.strip()) for value in users.split(","))
        except ValueError:
            raise ValueError("Private mode requires a negative channel ID and a comma-separated list of positive user IDs") from None
        if not (-(2**52) < archive_channel < 0 and all(0 < value < 2**52 for value in allowed_users)):
            raise ValueError("Invalid Telegram channel or user ID")

    brave_key = get("PICTOR_BRAVE_API_KEY") or None
    tineye_key = get("PICTOR_TINEYE_API_KEY") or None
    if (brave_key or tineye_key) and archive_channel is None:
        raise ValueError("Internet lookups require a private Pictor archive")
    if len(brave_key or "") > 512 or len(tineye_key or "") > 512:
        raise ValueError("Invalid internet lookup API key")

    return Settings(
        bot_token=bot_token,
        api_key=api_key,
        api_base_url=base_url,
        model=model,
        reasoning_effort=reasoning_effort,
        proxy_url=get("PROXY_URL") or None,
        archive_channel_id=archive_channel,
        allowed_user_ids=allowed_users,
        brave_key=brave_key,
        tineye_key=tineye_key,
    )
