"""Opt-in TinEye copy matching: return source hints, never identity or tags.

The caller is responsible for a fresh, explicit confirmation before invoking
this function. It neither follows remote redirects nor opens returned links.
"""
import asyncio
from io import BytesIO
import json
import re
from urllib.parse import urlsplit, urlunsplit

import httpx
from PIL import Image, ImageOps

SEARCH_ENDPOINT = "https://api.tineye.com/rest/search/"
MAX_IMAGE_BYTES = 6 * 1024 * 1024
MAX_IMAGE_PIXELS = 10_000_000
MAX_RESPONSE_BYTES = 512 * 1024
TOTAL_TIMEOUT = 15
MIN_SCORE = 80
MAX_RESULTS = 3
CANDIDATE_LIMIT = 12

_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_PRIVATE_SUFFIXES = {"example", "internal", "invalid", "lan", "local", "localhost",
                     "onion", "test", "arpa", "home", "corp"}
_CC_SECOND_LEVEL = {"ac", "co", "com", "edu", "gov", "net", "nom", "org"}


class ReverseSearchError(Exception):
    """Sanitized failure with no provider data, private URL, secret or image."""


def _prepared_upload(data: bytes) -> bytes:
    if not isinstance(data, bytes) or not data or len(data) > MAX_IMAGE_BYTES:
        raise ReverseSearchError("image size unsupported")
    try:
        # Decode and re-encode so EXIF, GPS, text chunks and attachments are not uploaded.
        with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as source:
            if source.width * source.height > MAX_IMAGE_PIXELS or min(source.size) < 16:
                raise ReverseSearchError("image dimensions unsupported")
            if getattr(source, "is_animated", False):
                raise ReverseSearchError("animated image unsupported")
            source.draft("RGB", (1600, 1600))
            image = ImageOps.exif_transpose(source)
            image.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
            clean = Image.new("RGB", image.size, "white")
            if image.mode in ("RGBA", "LA") or "transparency" in image.info:
                opaque = image.convert("RGBA")
                clean.paste(opaque, mask=opaque.getchannel("A"))
            else:
                clean.paste(image.convert("RGB"))
            output = BytesIO()
            clean.save(output, "JPEG", quality=86)
            return output.getvalue()
    except ReverseSearchError:
        raise
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise ReverseSearchError("invalid image") from None


def _public_link(value):
    # This is deliberately syntactic validation, not a DNS/existence check. No
    # requests are issued to arbitrary backlinks and no claim of origin is made.
    if not isinstance(value, str) or not 1 <= len(value) <= 1500:
        return None
    if any(ord(ch) < 33 or ord(ch) > 126 or ch in '\\<>"' for ch in value):
        return None
    try:
        url = urlsplit(value)
        if url.scheme != "https" or url.username is not None or url.password is not None:
            return None
        if url.port not in (None, 443) or not url.hostname:
            return None
        host = url.hostname.lower()
    except ValueError:
        return None
    labels = host.split(".")
    if len(labels) < 2 or not all(_HOST_LABEL.fullmatch(lb) for lb in labels):
        return None
    suffix = labels[-1]
    if suffix in _PRIVATE_SUFFIXES or not (
        (suffix.isalpha() and len(suffix) >= 2) or suffix.startswith("xn--")
    ):
        return None
    # Group common subdomains and common multi-label ccTLDs conservatively.
    site_length = 3 if len(suffix) == 2 and labels[-2] in _CC_SECOND_LEVEL else 2
    site = ".".join(labels[-site_length:])
    return site, urlunsplit(("https", host, url.path or "/", url.query, ""))


def _source_hints(payload):
    if not isinstance(payload, dict) or type(payload.get("code")) is not int or payload["code"] != 200:
        raise ReverseSearchError("provider rejected search")
    results = payload.get("results")
    matches = results.get("matches") if isinstance(results, dict) else None
    if not isinstance(matches, list):
        raise ReverseSearchError("invalid provider response")
    eligible = []
    for match in matches[:CANDIDATE_LIMIT]:
        if not isinstance(match, dict):
            continue
        score = match.get("score")
        if type(score) not in (int, float) or not MIN_SCORE <= score <= 100:
            continue
        links = match.get("backlinks")
        if isinstance(links, list):
            eligible.append((score, links))
    sites = set()
    links = []
    for _, backlinks in sorted(eligible, key=lambda match: match[0], reverse=True):
        for entry in backlinks[:20]:
            backlink = _public_link(entry.get("backlink")) if isinstance(entry, dict) else None
            if not backlink:
                continue
            site, link = backlink
            if site not in sites:
                sites.add(site)
                links.append(link)
                if len(links) == MAX_RESULTS:
                    return tuple(links)
    return tuple(links)


async def find_image_sources(http_client: httpx.AsyncClient, key: str, photo_bytes: bytes) -> tuple[str, ...]:
    """Return copy-match page URLs from exactly one confirmed image lookup."""
    if not isinstance(key, str) or not re.fullmatch(r"[!-~]{1,256}", key):
        raise ReverseSearchError("provider key missing or invalid")
    try:
        async with asyncio.timeout(TOTAL_TIMEOUT):
            image = await asyncio.to_thread(_prepared_upload, photo_bytes)
            async with http_client.stream(
                "POST", SEARCH_ENDPOINT,
                headers={"X-API-Key": key, "Accept": "application/json"},
                data={"offset": "0", "limit": str(CANDIDATE_LIMIT), "sort": "score", "order": "desc"},
                files={"image_upload": ("image.jpg", image, "image/jpeg")},
                timeout=httpx.Timeout(10.0, connect=5.0),
                follow_redirects=False,
            ) as response:
                if response.status_code != 200:
                    raise ReverseSearchError("provider HTTP failure")
                body = bytearray()
                async for part in response.aiter_bytes(chunk_size=8192):
                    if len(body) + len(part) > MAX_RESPONSE_BYTES:
                        raise ReverseSearchError("provider response too large")
                    body.extend(part)
        return _source_hints(json.loads(body))
    except (httpx.HTTPError, TimeoutError, ValueError, RecursionError):
        raise ReverseSearchError("provider request failed") from None
