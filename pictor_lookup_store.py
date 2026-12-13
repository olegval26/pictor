"""Private archive lookup metadata; no credentials or image data are stored."""
from contextlib import closing
import json
import sqlite3

DB_PATH = "bot_images.db"


def init_lookup_index(conn):
    conn.execute(
        """CREATE TABLE IF NOT EXISTS image_lookup (
             image_id INTEGER PRIMARY KEY,
             web_result TEXT,
             reverse_result TEXT
           )"""
    )
    conn.execute(
        """CREATE TRIGGER IF NOT EXISTS image_lookup_cleanup
           AFTER DELETE ON images BEGIN
             DELETE FROM image_lookup WHERE image_id = OLD.id;
           END"""
    )


def lookup_record(row_id, chat_id, message_id=None):
    """Return file ID and prior lookups for the exact archived record."""
    query = """SELECT i.file_id, l.web_result, l.reverse_result
               FROM images i LEFT JOIN image_lookup l ON l.image_id = i.id
               WHERE i.id = ? AND i.chat_id = ?"""
    params = [row_id, chat_id]
    if message_id is not None:
        query += " AND i.bot_message_id = ?"
        params.append(message_id)
    with closing(sqlite3.connect(DB_PATH)) as conn:
        return conn.execute(query, params).fetchone()


def _write(row_id, chat_id, file_id, kind, value, new_tags=()):
    encoded = json.dumps(value, ensure_ascii=False)
    col = {"web": "web_result", "reverse": "reverse_result"}[kind]
    with closing(sqlite3.connect(DB_PATH)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT tags FROM images WHERE id = ? AND chat_id = ? AND file_id = ?",
            (row_id, chat_id, file_id),
        ).fetchone()
        if row is None:
            return False
        conn.execute(
            f"""INSERT INTO image_lookup (image_id, {col}) VALUES (?, ?)
                ON CONFLICT(image_id) DO UPDATE SET {col}=excluded.{col}""",
            (row_id, encoded),
        )
        if new_tags:
            old_tags = [tag.strip() for tag in (row[0] or "").split(",") if tag.strip()]
            merged = dict.fromkeys(old_tags + list(new_tags))
            conn.execute("UPDATE images SET tags = ? WHERE id = ?", (", ".join(merged), row_id))
        return True


def save_web_evidence(row_id, chat_id, file_id, evidence):
    return _write(row_id, chat_id, file_id, "web",
                  [{"tag": x.tag, "sources": list(x.sources)} for x in evidence],
                  tuple(x.tag for x in evidence))


def save_reverse_sources(row_id, chat_id, file_id, urls):
    return _write(row_id, chat_id, file_id, "reverse", list(urls))
