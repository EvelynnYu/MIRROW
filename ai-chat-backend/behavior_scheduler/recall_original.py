"""Read original utterances and their attachments from the same session and message IDs."""
from __future__ import annotations

import asyncio
import re
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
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
_DAY_RE = re.compile(r"(?<!\d)(\d{4})(?:年(\d{1,2})月(\d{1,2})日|-(\d{1,2})-(\d{1,2}))(?!\d)")
_MONTH_RE = re.compile(r"(?<!\d)(\d{4})(?:年(\d{1,2})月|-(\d{1,2}))(?![-\d月])")


def _extract_calendar_scope(body: str) -> tuple[str, str, str]:
    """Extract an unquoted YYYY-MM-DD or YYYY-MM scope without touching quoted literals."""
    masked_chars = list(body)
    for qm in _QUOTE.finditer(body):
        for i in range(qm.start(), qm.end()):
            masked_chars[i] = "\x00"
    masked = "".join(masked_chars)

    for m in _DAY_RE.finditer(masked):
        y = int(m.group(1))
        mon = int(m.group(2) or m.group(4))
        day = int(m.group(3) or m.group(5))
        try:
            iso_day = date(y, mon, day).isoformat()
        except ValueError:
            continue
        cleaned = re.sub(
            r"\s+",
            " ",
            body[:m.start()].rstrip(" ，,:：") + " " + body[m.end():].lstrip(" ，,:："),
        ).strip()
        return cleaned, iso_day, ""

    for m in _MONTH_RE.finditer(masked):
        y = int(m.group(1))
        mon = int(m.group(2) or m.group(3))
        if 1 <= mon <= 12:
            cleaned = re.sub(
                r"\s+",
                " ",
                body[:m.start()].rstrip(" ，,:：") + " " + body[m.end():].lstrip(" ，,:："),
            ).strip()
            return cleaned, "", f"{y:04d}-{mon:02d}"

    return body, "", ""


def _quoted(text):
    return tuple(m[m.lastindex] for m in _QUOTE.finditer(text))


def _normalize_speaker(value):
    raw = str(value or '').strip().casefold()
    if raw in {'k', 'ai', 'assistant', '助手'}:
        return 'assistant'
    if raw in {'human', 'user', '人类伙伴'}:
        return 'user'
    return ''


def _extract_clues(body):
    """Extract quoted phrases (preserving spaces) plus whitespace-separated keywords."""
    parts = []
    pos = 0
    for match in _QUOTE.finditer(body):
        unquoted = body[pos:match.start()]
        for token in re.split(r'[\s\u3000]+', unquoted):
            cleaned = token.strip('“”"「」‘’\'')
            if cleaned:
                parts.append(cleaned)
        quoted = match[match.lastindex].strip()
        if quoted:
            parts.append(quoted)
        pos = match.end()
    for token in re.split(r'[\s\u3000]+', body[pos:]):
        cleaned = token.strip('“”"「」‘’\'')
        if cleaned:
            parts.append(cleaned)
    return tuple({term.casefold(): term for term in parts}.values())


def _has_active_date_column(db):
    return any(row[1] == 'active_date' for row in db.execute("PRAGMA table_info(conversation_messages)"))


def _anchor_active_date(db, session_id, current_id):
    if not current_id or not _has_active_date_column(db):
        return ''
    row = db.execute(
        "SELECT active_date FROM conversation_messages WHERE session_id=? AND message_id=?",
        (session_id, current_id),
    ).fetchone()
    return str(row['active_date'] or '').strip() if row else ''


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
                        images_only=False, excluded_ids=(), calendar_day='', calendar_month='',
                        exclude_active_date='', require_all_terms=False):
    zone = ZoneInfo(TIMEZONE)
    clauses = ["session_id=?", "message_id<>?", "message_id<>''", "role IN ('user','assistant')"]
    args = [session_id, current_id]
    if role:
        clauses.append("role=?")
        args.append(role)
    if mid:
        clauses.append("message_id=?")
        args.append(mid)
    if exclude_active_date and not mid and not target and not calendar_day and not calendar_month and _has_active_date_column(db):
        clauses.append("COALESCE(active_date, '')<>?")
        args.append(exclude_active_date)
    if target or calendar_day:
        # The narrow indexed range also covers historical UTC and naive stamps.
        day = target.date() if target else datetime.fromisoformat(calendar_day).date()
        clauses.extend(["timestamp>=?", "timestamp<?"])
        args.extend((day + timedelta(days=days)).isoformat() for days in (-1, 2))
    elif calendar_month:
        year_num, month_num = (int(part) for part in calendar_month.split("-"))
        month_start = date(year_num, month_num, 1)
        next_month = date(year_num + (month_num == 12), (month_num % 12) + 1, 1)
        clauses.extend(["timestamp>=?", "timestamp<?"])
        args.extend(((month_start - timedelta(days=1)).isoformat(), (next_month + timedelta(days=1)).isoformat()))
    if terms:
        joiner = " AND " if require_all_terms else " OR "
        clauses.append("(" + joiner.join("instr(lower(content), lower(?))>0" for _ in terms) + ")")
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
    term_check = all if require_all_terms else any
    for rowid, timestamp in db.execute(sql, args):
        stamp = parse_ts(timestamp).astimezone(zone)
        if calendar_day and stamp.date().isoformat() != calendar_day:
            continue
        if calendar_month and stamp.strftime('%Y-%m') != calendar_month:
            continue
        if target and stamp.replace(second=0, microsecond=0) != target:
            continue
        row = db.execute("SELECT rowid AS original_rowid, * FROM conversation_messages WHERE rowid=?", (rowid,)).fetchone()
        if row['message_id'] in excluded_ids:
            continue
        clean = _spoken_text(row)
        if clean is None:
            continue
        if terms and not term_check(term.casefold() in clean.casefold() for term in terms):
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


def _expand_hit_neighbors(db, anchor_row, anchor_stamp, *, session_id, current_id, anchor_cutoff=None,
                          before=2, after=2, max_gap_seconds=900, excluded_ids=(), neighbor_width=320):
    """Collect up to ±before/after contiguous chat turns within max_gap_seconds on the same active day."""
    if before <= 0 and after <= 0:
        return [], []
    zone = ZoneInfo(TIMEZONE)
    cols = set(anchor_row.keys())
    has_active_date = 'active_date' in cols and bool(anchor_row['active_date'])
    base_clauses = ["session_id=?", "message_id<>?", "message_id<>''", "role IN ('user','assistant')"]
    base_args = [session_id, current_id]
    if has_active_date:
        base_clauses.append("active_date=?")
        base_args.append(anchor_row['active_date'])
    row_rowid = anchor_row['original_rowid'] if 'original_rowid' in cols else anchor_row['rowid']
    anchor_local = anchor_stamp.isoformat()

    def _collect(rows, *, limit_count):
        collected = []
        cursor_stamp = anchor_stamp
        for row in rows:
            mid = row['message_id']
            if mid in excluded_ids or mid == anchor_row['message_id']:
                break
            row_stamp = parse_ts(row['timestamp']).astimezone(zone)
            if abs((row_stamp - cursor_stamp).total_seconds()) > max_gap_seconds:
                break
            clean = _spoken_text(row)
            has_image = any(_attachments(row))
            if clean is None or (not clean and not has_image):
                continue
            excerpt = clean if len(clean) <= neighbor_width else clean[: neighbor_width - 1] + '…'
            collected.append((mid, row_stamp.strftime('%Y-%m-%d %H:%M:%S'), row['role'], excerpt, has_image))
            cursor_stamp = row_stamp
            if len(collected) >= limit_count:
                break
        return collected

    prev_entries = []
    if before > 0:
        prev_sql = (
            f"SELECT rowid AS original_rowid, * FROM conversation_messages WHERE {' AND '.join(base_clauses)} "
            "AND (local_stamp(timestamp), rowid) < (?, ?) "
            "ORDER BY local_stamp(timestamp) DESC, rowid DESC LIMIT ?"
        )
        prev_rows = db.execute(prev_sql, (*base_args, anchor_local, row_rowid, before * 4 + len(excluded_ids) + 4)).fetchall()
        prev_entries = list(reversed(_collect(prev_rows, limit_count=before)))

    next_entries = []
    if after > 0:
        after_clauses = [*base_clauses, "(local_stamp(timestamp), rowid) > (?, ?)"]
        after_args = [*base_args, anchor_local, row_rowid]
        if anchor_cutoff is not None:
            after_clauses.append("(local_stamp(timestamp), rowid) < (?, ?)")
            after_args.extend(anchor_cutoff)
        next_sql = (
            f"SELECT rowid AS original_rowid, * FROM conversation_messages WHERE {' AND '.join(after_clauses)} "
            "ORDER BY local_stamp(timestamp) ASC, rowid ASC LIMIT ?"
        )
        next_rows = db.execute(next_sql, (*after_args, after * 4 + len(excluded_ids) + 4)).fetchall()
        next_entries = _collect(next_rows, limit_count=after)

    return prev_entries, next_entries


def _read_originals(session_id, current_id, terms, *, target=None, role='', mid='', earliest=False,
                    images_only=False, limit=5, db_path=None, excluded_ids=(), calendar_day='', calendar_month=''):
    with closing(_open_originals(db_path)) as db:
        matches = _matching_originals(db, session_id, current_id, terms, target=target, role=role, mid=mid,
                                      earliest=earliest, images_only=images_only,
                                      excluded_ids=excluded_ids, calendar_day=calendar_day,
                                      calendar_month=calendar_month)
        return [_original_hit(*item, terms, 2400 if mid else 420) for item in islice(matches, limit)]


def read_originals_with_context(session_id, current_id, terms, *, target=None, role='', mid='', earliest=False,
                                images_only=False, limit=5, db_path=None, excluded_ids=(), calendar_day='',
                                calendar_month='', before=2, after=2, max_gap_seconds=900,
                                exclude_current_active_day=True):
    """Return matched original messages together with up to ±before/after contiguous context turns."""
    with closing(_open_originals(db_path)) as db:
        exclude_active_date = _anchor_active_date(db, session_id, current_id) if exclude_current_active_day else ''
        anchor_cutoff = db.execute(
            "SELECT local_stamp(timestamp), rowid FROM conversation_messages WHERE session_id=? AND message_id=?",
            (session_id, current_id),
        ).fetchone()
        matches = list(islice(
            _matching_originals(db, session_id, current_id, terms, target=target, role=role, mid=mid,
                                earliest=earliest, images_only=images_only,
                                excluded_ids=excluded_ids, calendar_day=calendar_day,
                                calendar_month=calendar_month, exclude_active_date=exclude_active_date),
            limit,
        ))
        if not matches:
            return [], []
        anchor_hits = []
        windows = []
        for row, stamp, clean, has_image in matches:
            hit = _original_hit(row, stamp, clean, has_image, terms, 2400 if mid else 420)
            anchor_hits.append(hit)
            prev_entries, next_entries = _expand_hit_neighbors(
                db,
                row,
                stamp,
                session_id=session_id,
                current_id=current_id,
                anchor_cutoff=anchor_cutoff,
                before=before,
                after=after,
                max_gap_seconds=max_gap_seconds,
                excluded_ids=excluded_ids,
            )
            group = [(*entry, False) for entry in prev_entries] + [(*hit, True)] + [(*entry, False) for entry in next_entries]
            windows.append(group)

        merged_groups = []
        for group in windows:
            group_ids = {item[0] for item in group}
            overlap_idx = next(
                (idx for idx, existing in enumerate(merged_groups) if group_ids.intersection(item[0] for item in existing)),
                None,
            )
            if overlap_idx is None:
                merged_groups.append(group)
                continue
            by_id = {}
            for item in [*merged_groups[overlap_idx], *group]:
                key = item[0]
                prev_item = by_id.get(key)
                if prev_item is None or (item[5] and not prev_item[5]) or (item[5] == prev_item[5] and len(item[3]) > len(prev_item[3])):
                    by_id[key] = item
            merged_groups[overlap_idx] = sorted(by_id.values(), key=lambda x: (x[1], x[0]))
        return merged_groups, anchor_hits


def format_original_group(group):
    """Format a hit or a merged chronological exchange window for AI."""
    if len(group) == 1:
        key, stamp, who, words, has_image, _is_hit = group[0]
        attachment = '〔有附图〕' if has_image else ''
        return f"{stamp} {'人类伙伴' if who == 'user' else 'AI'}（#{key}）{attachment}\n{words or '〔附图消息〕'}"
    lines = []
    for key, stamp, who, words, has_image, is_hit in group:
        label = '人类伙伴' if who == 'user' else 'AI'
        marker = '▶ ' if is_hit else ''
        attachment = '〔有附图〕' if (has_image and is_hit) else ''
        tag = '【命中原话】' if is_hit else ''
        lines.append(f"{marker}{stamp} {label}（#{key}）{attachment}{tag}\n{words or '〔附图消息〕'}")
    return '\n'.join(lines)


async def recall_original_message(query, limit, *, speaker=None, exclude_current_active_day=True):
    from .execution_context import get_request_identity
    session_id, current_id, _ = get_request_identity()
    if not query or not session_id:
        return ToolResult(ToolStatus.ERROR, '', error='查原话需要当前对话，以及短句、日期和分钟或消息编号。')
    earliest = query.startswith('最早 ')
    body = query.removeprefix('最早 ').strip()
    role = _normalize_speaker(speaker)
    leading = re.match(r'^(人类伙伴|AI|K)\s*[:：]\s*', body, flags=re.IGNORECASE)
    if leading:
        if not role:
            role = 'user' if leading[1] == '人类伙伴' else 'assistant'
        body = body[leading.end():].strip()
    trailing = re.search(r'\s+(人类伙伴|AI|K)\s*[:：]\s*$', body, flags=re.IGNORECASE)
    if trailing:
        if not role:
            role = 'user' if trailing[1] == '人类伙伴' else 'assistant'
        body = body[:trailing.start()].strip()
    mid = body[1:].strip() if body.startswith('#') else ''
    if body.startswith('#') and not mid:
        return ToolResult(ToolStatus.ERROR, '', error='请在 # 后写上原消息编号。')
    target = None
    calendar_day = ""
    calendar_month = ""
    if not mid and (clock := _STAMP.match(body)):
        try:
            target = _minute(clock)
        except ValueError:
            return ToolResult(ToolStatus.ERROR, '', error='原消息的日期或时间无效。')
        body = body[clock.end():].lstrip(' ，,：:')
    elif not mid:
        body, calendar_day, calendar_month = _extract_calendar_scope(body)
    clues = () if mid else _extract_clues(body)
    if not (clues or target or mid or calendar_day or calendar_month):
        return ToolResult(ToolStatus.ERROR, '', error='查原话需要一个可定位的线索。')
    cap = max(1, min(int(limit or 5), 10))
    if not target and not mid and 2 <= len(clues) <= 5:
        from .recall_original_turns import read_matching_turns
        return await asyncio.to_thread(
            read_matching_turns, session_id, current_id, clues, role=role,
            earliest=earliest, limit=1 if earliest else cap,
            calendar_day=calendar_day, calendar_month=calendar_month,
            exclude_current_active_day=exclude_current_active_day,
        )
    all_groups, all_hits = await asyncio.to_thread(
        read_originals_with_context,
        session_id,
        current_id,
        clues,
        target=target,
        role=role,
        mid=mid,
        earliest=earliest,
        limit=1 if earliest else max(cap, 2),
        calendar_day=calendar_day,
        calendar_month=calendar_month,
        before=2,
        after=2,
        exclude_current_active_day=exclude_current_active_day,
    )
    selected_hits = all_hits[:cap]
    ids = [item[0] for item in selected_hits]
    selected_id_set = set(ids)
    content = [
        format_original_group(group)
        for group in all_groups
        if any(item[5] and item[0] in selected_id_set for item in group)
    ]
    if len(all_hits) > 1:
        content.append("要读其中一条及其附图，可以用「查原话 #消息编号」。")
    if (calendar_day or calendar_month) and not clues and all_hits:
        content.append("要按顺序读某天整天原话，可用 bookshelf 翻当天对话。")
    image_ids = ids if len(all_hits) == 1 and all_hits[0][4] else []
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
