"""Small, channel-scoped perceptual index for possible duplicate suggestions."""
from contextlib import closing
from dataclasses import dataclass
import hashlib
from io import BytesIO
import json
import sqlite3
from threading import BoundedSemaphore

from PIL import Image, ImageOps, ImageStat

MAX_BYTES = 6 * 1024 * 1024
MAX_PIXELS = 10_000_000
MAX_CANDIDATES = 300
_decode_slots = BoundedSemaphore(2)
# Full image first; the other views cover small symmetric and off-center crops.
VIEWS = ((0, 0, 100, 100), (5, 5, 95, 95), (9, 9, 91, 91),
         (0, 0, 90, 90), (10, 0, 100, 90), (0, 10, 90, 100),
         (10, 10, 100, 100))


@dataclass
class DuplicateProbe:
    row_id: int
    chat_id: int
    message_id: int
    match: int | None = None

    def notice(self):
        channel = str(self.chat_id)
        if self.match and channel.startswith("-100") and channel[4:].isdigit():
            return (f'\n🔎 Возможный дубль: <a href="https://t.me/c/'
                    f'{channel[4:]}/{self.match}">предыдущее фото</a>. '
                    'Обе записи сохранены.')
        return ""


def init_duplicate_index(conn):
    conn.execute(
        """CREATE TABLE IF NOT EXISTS image_signatures (
            image_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            signature TEXT NOT NULL,
            PRIMARY KEY (channel_id, image_id)
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS image_signatures_recent "
        "ON image_signatures (channel_id, message_id DESC)"
    )
    conn.execute(
        """CREATE TRIGGER IF NOT EXISTS image_signatures_cleanup
        AFTER DELETE ON images BEGIN
            DELETE FROM image_signatures WHERE image_id = OLD.id;
        END"""
    )
    # The cleanup trigger traverses image_id independent of channel.
    conn.execute("CREATE INDEX IF NOT EXISTS image_signatures_image ON image_signatures (image_id)")


def _signature(data):
    if not data or len(data) > MAX_BYTES:
        return None
    with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as source:
        if source.width * source.height > MAX_PIXELS or min(source.size) < 16:
            return None
        source.draft("RGB", (384, 384))
        image = ImageOps.exif_transpose(source)
        image.thumbnail((384, 384))
        if image.mode in ("RGBA", "LA") or "transparency" in image.info:
            rgba = image.convert("RGBA")
            image = Image.new("RGB", rgba.size, "white")
            image.paste(rgba, mask=rgba.getchannel("A"))
        else:
            image = image.convert("RGB")
        width, height = image.size
        features = []
        for left, top, right, bottom in VIEWS:
            crop = image.crop((width * left // 100, height * top // 100,
                               width * right // 100, height * bottom // 100))
            sample = crop.resize((9, 9), Image.Resampling.LANCZOS)
            gray = sample.convert("L")
            pixels = gray.tobytes()
            # Featureless near-solid screens/panels should only match byte-for-byte.
            if ImageStat.Stat(gray).stddev[0] < 14:
                features.append(None)
                continue
            bits = 0
            for y in range(8):
                for x in range(8):
                    i = y * 9 + x
                    bits = (bits << 1) | (pixels[i] > pixels[i + 1])
                    bits = (bits << 1) | (pixels[i] > pixels[i + 9])
            colors = sample.resize((2, 2), Image.Resampling.BOX).tobytes()
            features.append((bits, tuple(colors)))
        return hashlib.sha256(data).hexdigest(), features


def _distance(new, prior):
    if new[0] == prior[0]:
        return 0
    best = None
    # Compare full-to-full or full-to-crop in either direction. Avoid matching
    # only a tiny common window by never comparing two cropped views.
    views = [(new[1][0], v) for v in prior[1]]
    views += [(v, prior[1][0]) for v in new[1][1:]]
    for a, b in views:
        if a is None or b is None:
            continue
        shape = (a[0] ^ b[0]).bit_count()
        if shape > 16:
            continue
        color = sum(abs(x - y) for x, y in zip(a[1], b[1]))
        if color > 285:
            continue
        score = 1 + shape * 24 + color
        if best is None or score < best:
            best = score
    return best


def index_photo_and_find_duplicate(db_path, probe, data):
    # Bound simultaneous decodes even if the async caller times out; don't
    # delay archive/provider processing while another worker holds the limit.
    if not _decode_slots.acquire(blocking=False):
        return None
    try:
        signature = _signature(data)
    finally:
        _decode_slots.release()
    if signature is None:
        return None
    with closing(sqlite3.connect(db_path)) as conn, conn:
        # Keep the first known post for the same Telegram file, never link to
        # the very same message, and do not resurrect an archive row deleted
        # while its image was downloading.
        conn.execute(
            """INSERT INTO image_signatures (image_id, channel_id, message_id, signature)
            SELECT id, ?, ?, ? FROM images WHERE id = ?
            ON CONFLICT(channel_id, image_id) DO NOTHING""",
            (probe.chat_id, probe.message_id, json.dumps(signature), probe.row_id),
        )
        candidates = conn.execute(
            """SELECT s.message_id, s.signature, s.image_id FROM image_signatures AS s
            JOIN images AS i ON i.id = s.image_id
            WHERE s.channel_id = ? AND s.message_id < ?
              AND (i.chat_id = s.channel_id OR i.chat_id IS NULL)
            ORDER BY s.message_id DESC LIMIT ?""",
            (probe.chat_id, probe.message_id, MAX_CANDIDATES),
        ).fetchall()
    result = None
    for message_id, encoded, row_id in candidates:
        try:
            score = 0 if row_id == probe.row_id else _distance(signature, json.loads(encoded))
        except (TypeError, IndexError, ValueError):
            continue  # Ignore malformed older fingerprints; preserve the archive.
        if score is not None and (result is None or score < result[0]):
            result = score, message_id
            if score == 0:
                break
    return result[1] if result is not None else None
