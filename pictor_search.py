"""Small, local description search and backward-compatible vision parsing."""
import json
import re
import unicodedata

DESCRIPTION_LIMIT = 800
# Bound Python ranking on a first-generation Pi; exact tags remain unbounded.
SOFT_CANDIDATES = 400
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_STOP = frozenset("""
    а без бы в во где да для до и из или как к ко на над не но о об от по под
    при про с со у что это этот эта то тот там такой когда который которая
    найди покажи ищу мем мемчик картинка фото изображение
    a an and are as at by for from in is it of on or that the this to was
    were where with find show me looking image picture photo meme
""".split())
# A small set of common Russian inflections; we also keep the original token.
_RU_ENDINGS = (
    "иями", "ями", "ами", "ого", "ему", "ому", "ими", "ыми", "ая", "яя",
    "ое", "ее", "ые", "ие", "ой", "ей", "ый", "ий", "ых", "их", "ом", "ем",
    "ах", "ях", "ов", "ев", "ам", "ям", "ую", "юю", "а", "я", "у", "ю",
    "ы", "и", "е", "о",
)


class VisionTags(list):
    """Keep the internal tag-list contract while carrying an optional description."""

    def __init__(self, tags, description="", web_clues=()):
        super().__init__(tags)
        self.description = description
        self.web_clues = web_clues


def parse_vision_response(content):
    raw = (content or "").strip()
    if raw.startswith("```") and raw.endswith("```"):
        first, _, rest = raw.partition("\n")
        if first.strip().casefold() in {"```", "```json"}:
            raw = rest[:-3].strip()
    note = ""
    clues = ()
    if raw.startswith(("{", "[")):
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("Vision response must contain a tag object")
        raw_tags = parsed.get("tags", [])
        if isinstance(raw_tags, str):
            raw_tags = raw_tags.split(",")
        if not isinstance(raw_tags, list):
            raise ValueError("Vision response tags must be a list")
        tags = [part.strip().lower() for tag in raw_tags if isinstance(tag, str)
                for part in tag.split(",") if part.strip()]
        clues = parsed.get("web_clues", ())
        description = parsed.get("description")
        if isinstance(description, str):
            note = " ".join(description.split())[:DESCRIPTION_LIMIT].strip()
    else:
        tags = [tag.strip().lower() for tag in raw.split(",") if tag.strip()]
    if not tags:
        raise ValueError("Vision service returned no tags")
    return VisionTags(tags, note, clues)


def _words(text):
    return _WORD.findall(unicodedata.normalize("NFKC", text).casefold().replace("ё", "е"))


def _stem(token):
    if re.fullmatch(r"[а-я]+", token):
        for suffix in _RU_ENDINGS:
            if len(token) - len(suffix) >= 3 and token.endswith(suffix):
                return token[:-len(suffix)]
    elif token.isascii() and len(token) > 4 and token.endswith("s"):
        return token[:-1]
    return token


def _within_typo(a, b):
    """One edit, including adjacent transposition; short words never fuzzy-match."""
    if len(a) < 4 or len(b) < 3 or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        different = []
        for i, (x, y) in enumerate(zip(a, b)):
            if x != y:
                different.append(i)
                if len(different) > 2:
                    return False
        return len(different) < 2 or (
            different[1] == different[0] + 1
            and a[different[0]] == b[different[1]]
            and a[different[1]] == b[different[0]]
        )
    shorter, longer = sorted((a, b), key=len)
    i = next((i for i, (x, y) in enumerate(zip(shorter, longer)) if x != y), len(shorter))
    return shorter[i:] == longer[i + 1:]


def description_terms(query):
    if any(c in query for c in ("%", "_", "\\")):
        return ()
    words = tuple(dict.fromkeys(w for w in _words(query[:256]) if w not in _STOP))
    # Don't silently drop requirements for an unusually long query.
    return words if 0 < len(words) <= 16 else ()


def matches_description(terms, tags, description):
    words = set(_words(tags + " " + description))
    stems = {_stem(w) for w in words}
    for term in terms:
        if term in words or _stem(term) in stems:
            continue
        if not any(_within_typo(term, word) for word in words):
            return False
    return True


def search_rows(conn, query, before, soft, page_size, chat_id):
    """Preserve exact-tag paging; append local description matches without duplicates."""
    conditions, params = [], []
    if chat_id is not None:
        conditions.append("chat_id = ?")
        params.append(chat_id)
    exact, exact_params = [], []
    for term in query.split():
        literal = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        exact.append("tags LIKE ? ESCAPE '\\'")
        exact_params.append(f"%{literal}%")

    def where(parts):
        return " WHERE " + " AND ".join(parts) if parts else ""

    page = []
    terms = description_terms(query)
    if not soft:
        id_cond = ["id < ?"] if before is not None else []
        id_params = [before] if before is not None else []
        rows = conn.execute(
            "SELECT id, file_id FROM images"
            + where(conditions + exact + id_cond) + " ORDER BY id DESC LIMIT ?",
            params + exact_params + id_params + [page_size + 1],
        ).fetchall()
        if len(rows) > page_size:
            return rows[:page_size], str(rows[page_size - 1][0])
        page.extend(rows)
    if not terms:
        return page, ""

    # Restrict the softer lookup to a stable per-channel recent window. Exact
    # tag matches are excluded here so no photo appears twice across pages.
    recent = conn.execute(
        "SELECT id FROM images" + where(conditions) + " ORDER BY id DESC LIMIT 1 OFFSET ?",
        params + [SOFT_CANDIDATES - 1],
    ).fetchone()
    fuzzy_conditions, fuzzy_params = list(conditions), list(params)
    if recent:
        fuzzy_conditions.append("id >= ?")
        fuzzy_params.append(recent[0])
    if soft and before is not None:
        fuzzy_conditions.append("id < ?")
        fuzzy_params.append(before)
    fuzzy_conditions.append("NOT COALESCE((" + " AND ".join(exact) + "), 0)")
    fuzzy_params.extend(exact_params)
    cursor = conn.execute(
        "SELECT id, file_id, substr(COALESCE(tags, ''), 1, 2000), "
        "substr(COALESCE(description, ''), 1, 800) FROM images"
        + where(fuzzy_conditions) + " ORDER BY id DESC LIMIT ?",
        fuzzy_params + [SOFT_CANDIDATES],
    )
    last_soft = None
    for row_id, file_id, tags, description in cursor:
        if not matches_description(terms, tags, description):
            continue
        if len(page) == page_size:
            return page, "s" + (str(last_soft) if last_soft is not None else "")
        page.append((row_id, file_id))
        last_soft = row_id
    return page, ""
