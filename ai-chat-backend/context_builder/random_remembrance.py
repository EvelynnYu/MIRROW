"""A low-frequency external seed for Wander planning.

The seed is drawn from AI's own older records — settled Wander impressions, old
diaries, old bookmarks, interest entries — never from the current day or the
last 36 hours, and it never feeds back into memory retrieval.  Rendering stays
plain: the section title carries the tone, the body is source material.
"""

from __future__ import annotations

import random
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

RECENT_EXCLUSION_HOURS = 36
WANDER_LOOKBACK_DAYS = 120
DIARY_LOOKBACK = 90
BOOKMARK_LOOKBACK = 200
MAX_TEXT = 140
RECENT_KEYS = 5

WANDER_DB_PATH = Path(__file__).resolve().parents[1] / "events" / "wander_runtime.db"

_recent_keys: list[str] = []


def _clip(text: Any) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= MAX_TEXT:
        return value
    return value[:MAX_TEXT].rstrip() + "…"


def _wander_impressions(now: datetime) -> list[tuple[str, str, str]]:
    path = WANDER_DB_PATH
    if not path.is_file():
        return []
    recent = (now - timedelta(hours=RECENT_EXCLUSION_HOURS)).isoformat()
    floor = (now - timedelta(days=WANDER_LOOKBACK_DAYS)).isoformat()
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            rows = conn.execute(
                """SELECT activity_id, summary, COALESCE(ended_at, created_at) AS settled_at
                   FROM wander_activities
                   WHERE state IN ('completed','interrupted','aborted')
                     AND summary IS NOT NULL AND TRIM(summary) != ''
                     AND COALESCE(ended_at, created_at) < ?
                     AND COALESCE(ended_at, created_at) >= ?
                   ORDER BY RANDOM() LIMIT 12""",
                (recent, floor),
            ).fetchall()
    except sqlite3.Error:
        return []
    return [
        (str(row["settled_at"])[:10], _clip(row["summary"]), f"wander:{row['activity_id']}")
        for row in rows
    ]


def _diaries(now: datetime) -> list[tuple[str, str, str]]:
    from event_chronicle import get_global_chronicle

    today = now.date().isoformat()
    out: list[tuple[str, str, str]] = []
    for entry in get_global_chronicle().list_diary_entries(limit=DIARY_LOOKBACK):
        date = str(getattr(entry, "date", "") or "")
        content = str(getattr(entry, "content", "") or "")
        if not content.strip() or not date or date >= today:
            continue
        out.append((date, _clip(content), f"diary:{date}"))
    return out


def _bookmarks(now: datetime) -> list[tuple[str, str, str]]:
    from event_chronicle import get_global_chronicle

    recent = (now - timedelta(hours=RECENT_EXCLUSION_HOURS)).isoformat()
    items, _total = get_global_chronicle().list_bookmarks(limit=BOOKMARK_LOOKBACK)
    out: list[tuple[str, str, str]] = []
    for item in items:
        created = str(item.get("created") or "")
        content = str(item.get("content") or "")
        if not content.strip() or (created and created >= recent):
            continue
        out.append((created[:10], _clip(content), f"bookmark:{item.get('bucket_id')}"))
    return out


def _interests(_now: datetime) -> list[tuple[str, str, str]]:
    try:
        from self_book import get_global_self_book

        book = get_global_self_book()
        entries = book.get_all_entries() if book else []
    except Exception:
        return []
    out: list[tuple[str, str, str]] = []
    for entry in entries:
        category = str(getattr(entry, "category", "") or "")
        body = str(getattr(entry, "body", "") or "")
        if "兴趣" not in category or not body.strip():
            continue
        out.append(("", _clip(body), f"interest:{getattr(entry, 'name', '')}"))
    return out


def draw(now: datetime | None = None) -> dict[str, str] | None:
    """Pick one older record, rotating the source pool each call."""
    current = now or datetime.now()
    # Dated old records first; a long-lived interest entry is only a fallback,
    # so the same few interests cannot become the standing answer.
    sources: list[tuple[str, Callable[[datetime], list[tuple[str, str, str]]]]] = [
        ("旧漫想", _wander_impressions),
        ("旧日记", _diaries),
        ("旧收藏", _bookmarks),
    ]
    random.shuffle(sources)
    sources.append(("兴趣", _interests))
    for label, loader in sources:
        try:
            items = [item for item in loader(current) if item[2] not in _recent_keys]
        except Exception:
            continue
        if not items:
            continue
        date, text, key = random.choice(items)
        _recent_keys.append(key)
        del _recent_keys[:-RECENT_KEYS]
        return {"source": label, "date": date, "text": text, "key": key}
    return None


def render(seed: dict[str, str] | None) -> str:
    if not seed:
        return ""
    date = str(seed.get("date") or "").strip()
    label = str(seed.get("source") or "").strip()
    text = str(seed.get("text") or "").strip()
    if not text:
        return ""
    body = f"{date}｜{label}：{text}" if date else f"{label}：{text}"
    return "[此刻莫名隐隐想到]\n" + body
