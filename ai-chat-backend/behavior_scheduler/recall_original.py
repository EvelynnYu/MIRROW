"""Read original utterances and their attachments from the same session and message IDs."""
from __future__ import annotations

import asyncio
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from itertools import islice
from pathlib import Path
from zoneinfo import ZoneInfo

from context_builder.event_history_adapter import adapt_history_for_context
from time_utils import TIMEZONE, parse_ts
from image_message_content import image_caption
from .base_tool import ToolResult, ToolStatus
from .bookshelf_images import _attachments, attach_source_images
from .bookshelf_search import _excerpt_span, sanitize_archive_text


_STAMP = re.compile(
    r"(?<!\d)(\d{4})(?:年(\d{1,2})月(\d{1,2})日\s*|-(\d{2})-(\d{2})[ T])"
    r"(\d{1,2})[:：](\d{2})(?![\d:：])"
)
_QUOTE = re.compile(r'“([^”\n]+)”|「([^」\n]+)」|"([^"\n]+)"|‘([^’\n]+)’')


def _quoted(text):
    return tuple(m[m.lastindex] for m in _QUOTE.finditer(text))


def _minute(match):
    year, month, day, iso_month, iso_day, hour, minute = match.groups()
    return datetime(int(year), int(month or iso_month), int(day or iso_day),
                    int(hour), int(minute), tzinfo=ZoneInfo(TIMEZONE))


def _open_originals(db_path=None):
    if db_path is None:
        from event_chronicle import get_global_chronicle
        db_path = get_global_chronicle().db_path
    db = sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    zone = ZoneInfo(TIMEZONE)
    db.create_function('local_stamp', 1, lambda s: parse_ts(s).astimezone(zone).isoformat(), deterministic=True)
    db.execute('BEGIN')
    return db


def _spoken_text(row):
    spoken = next((item for item in adapt_history_for_context([dict(row)])
                   if item.get('role') == row['role'] and item.get('message_id') == row['message_id']), None)
    if spoken is None:
        return None
    body = str(spoken.get('content') or '')
    return sanitize_archive_text(image_caption(body) if row['role'] == 'user' else body, limit=None)


def _matching_originals(db, session_id, current_id, terms, *, target=None, role='', mid='', earliest=False,
                        images_only=False, excluded_ids=(), calendar_day=''):
    zone = ZoneInfo(TIMEZONE)
    clauses = ["session_id=?", "message_id<>?", "message_id<>''", "role IN ('user','assistant')"]
    args = [session_id, current_id]
    if role:
        clauses.append("role=?")
        args.append(role)
    if mid:
        clauses.append("message_id=?")
        args.append(mid)
    if target or calendar_day:
        # The narrow indexed range also covers historical UTC and naive stamps.
        day = target.date() if target else datetime.fromisoformat(calendar_day).date()
        clauses.extend(["timestamp>=?", "timestamp<?"])
        args.extend((day + timedelta(days=days)).isoformat() for days in (-1, 2))
    if terms:
        clauses.append("(" + " OR ".join("instr(lower(content), lower(?))>0" for _ in terms) + ")")
        args.extend(terms)
    order = "ASC" if earliest else "DESC"
    anchor = db.execute("SELECT local_stamp(timestamp), rowid FROM conversation_messages "
                        "WHERE session_id=? AND message_id=?", (session_id, current_id)).fetchone()
    if anchor:
        clauses.append("(local_stamp(timestamp), rowid)<(?,?)")
        args.extend(anchor)
    # Only fetch bodies for matching candidates, not all messages in the session.
    sql = (f"SELECT rowid, timestamp FROM conversation_messages WHERE {' AND '.join(clauses)} "
           f"ORDER BY local_stamp(timestamp) {order}, rowid {order}")
    for rowid, timestamp in db.execute(sql, args):
        stamp = parse_ts(timestamp).astimezone(zone)
        if calendar_day and stamp.date().isoformat() != calendar_day:
            continue
        if target and stamp.replace(second=0, microsecond=0) != target:
            continue
        row = db.execute("SELECT rowid AS original_rowid, * FROM conversation_messages WHERE rowid=?", (rowid,)).fetchone()
        if row['message_id'] in excluded_ids:
            continue
        clean = _spoken_text(row)
        if clean is None:
            continue
        if terms and not any(term.casefold() in clean.casefold() for term in terms):
            continue
        has_image = any(_attachments(row))
        if (images_only and not has_image) or (not clean and not has_image):
            continue
        yield row, stamp, clean, has_image


def _original_hit(row, stamp, clean, has_image, terms, width):
    a, b = _excerpt_span(clean, terms, width)
    excerpt = ('…' if a else '') + clean[a:b] + ('…' if b < len(clean) else '')
    if len(terms) > 1 and len(clean) > width:
        present = [term for term in terms if term.casefold() in clean.casefold()]
        if any(term.casefold() not in excerpt.casefold() for term in present):
            spans = sorted(_excerpt_span(clean, [term], width // len(present)) for term in present)
            snippets = []
            for start, end in spans:
                if snippets and start <= snippets[-1][1]:
                    snippets[-1] = (snippets[-1][0], max(snippets[-1][1], end))
                else:
                    snippets.append((start, end))
            excerpt = ('…' if snippets[0][0] else '') + '…'.join(clean[start:end] for start, end in snippets)
            if snippets[-1][1] < len(clean):
                excerpt += '…'
    return row['message_id'], stamp.strftime('%Y-%m-%d %H:%M:%S'), row['role'], excerpt, has_image


def _read_originals(session_id, current_id, terms, *, target=None, role='', mid='', earliest=False,
                    images_only=False, limit=5, db_path=None, excluded_ids=(), calendar_day=''):
    with closing(_open_originals(db_path)) as db:
        matches = _matching_originals(db, session_id, current_id, terms, target=target, role=role, mid=mid,
                                      earliest=earliest, images_only=images_only,
                                      excluded_ids=excluded_ids, calendar_day=calendar_day)
        return [_original_hit(*item, terms, 2400 if mid else 420) for item in islice(matches, limit)]


async def recall_original_message(query, limit):
    from .execution_context import get_request_identity
    session_id, current_id, _ = get_request_identity()
    if not query or not session_id:
        return ToolResult(ToolStatus.ERROR, '', error='查原话需要当前对话，以及短句、日期和分钟或消息编号。')
    earliest = query.startswith('最早 ')
    body = query.removeprefix('最早 ').strip()
    speaker = re.match(r'^(人类伙伴|AI)\s*[:：]\s*', body)
    role = ''
    if speaker:
        role = 'user' if speaker[1] == '人类伙伴' else 'assistant'
        body = body[speaker.end():]
    mid = body[1:].strip() if body.startswith('#') else ''
    if body.startswith('#') and not mid:
        return ToolResult(ToolStatus.ERROR, '', error='请在 # 后写上原消息编号。')
    target = None
    if not mid and (clock := _STAMP.match(body)):
        try:
            target = _minute(clock)
        except ValueError:
            return ToolResult(ToolStatus.ERROR, '', error='原消息的日期或时间无效。')
        body = body[clock.end():].lstrip(' ，,：:')
    terms = () if mid else _quoted(body) or ((body,) if body else ())
    if not (terms or target or mid):
        return ToolResult(ToolStatus.ERROR, '', error='查原话需要一个可定位的线索。')
    cap = max(1, min(int(limit or 5), 10))
    clues = tuple({term.casefold(): term for term in terms}.values())
    if not target and not mid and 2 <= len(clues) <= 3:
        from .recall_original_turns import read_matching_turns
        return await asyncio.to_thread(read_matching_turns, session_id, current_id, clues, role=role,
                                       earliest=earliest, limit=1 if earliest else cap)
    hits = await asyncio.to_thread(_read_originals, session_id, current_id, terms, target=target,
                                  role=role, mid=mid, earliest=earliest, limit=1 if earliest else max(cap, 2))
    ids = [item[0] for item in hits[:cap]]
    content = [f"{stamp} {'人类伙伴' if who == 'user' else 'AI'}（#{key}）\n{words or '〔附图消息〕'}"
               for key, stamp, who, words, _ in hits[:cap]]
    if len(hits) > 1:
        content.append("要读其中一条及其附图，可以用「查原话 #消息编号」。")
    image_ids = ids if len(hits) == 1 and hits[0][4] else []
    result = ToolResult(ToolStatus.SUCCESS, '\n\n'.join(content) or '当前对话中没有找到符合这些线索的原消息。',
                        extra_data={'memory_v2_search': {'status': 'recalled' if ids else 'no_hits',
                            'source': 'conversation', 'selected_source_message_ids': ids,
                            'image_source_message_ids': image_ids}})
    return await attach_source_images(result, image_ids) if image_ids else result


async def recall_images_by_time(image_at, query, detail, session_id, excluded_id):
    """Compatibility with saved memory calls that ask for photos by time."""
    exact_time = image_at is not None
    if not exact_time and not detail:
        return None
    quotes = _quoted(query)
    if exact_time:
        match = _STAMP.fullmatch(str(image_at).strip())
        if not match:
            return ToolResult(ToolStatus.ERROR, "", error="请用 YYYY-MM-DD HH:MM 指明附图原消息的日期和时间。")
    else:
        stamps = list(_STAMP.finditer(query)) if quotes else []
        if len(stamps) != 1:
            return None
        match = stamps[0]
    try:
        minute = _minute(match)
    except ValueError:
        return ToolResult(ToolStatus.ERROR, "", error="附图原消息的日期或时间无效。") if exact_time else None
    if not session_id:
        if exact_time:
            return ToolResult(status=ToolStatus.ERROR, content="", error="本轮缺少原对话，无法按时间定位附图。")
        return None
    hits = await asyncio.to_thread(_read_originals, session_id, excluded_id, quotes, target=minute,
                                  images_only=True, limit=None)
    source_ids = [item[0] for item in hits]
    if not source_ids and not exact_time:
        return None
    stamp = minute.strftime("%Y-%m-%d %H:%M")
    text = (f"{stamp} 的对话中找到 {len(source_ids)} 条附图原消息。" if source_ids else
            f"{stamp} 的对话中没有找到符合这些线索的附图原消息。")
    result = ToolResult(status=ToolStatus.SUCCESS, content=text, extra_data={"memory_v2_search": {
        "status": "recalled" if source_ids else "no_hits", "image_at": stamp,
        "image_source_message_ids": source_ids, "selected_source_message_ids": source_ids,
    }})
    return await attach_source_images(result, source_ids) if source_ids else result
