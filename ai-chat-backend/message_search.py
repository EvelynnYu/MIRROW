"""Read-only, cursor-paged search over persisted chat rows and visible attachments.

SQLite applies session/cursor ordering and LIMIT. The deterministic predicate
projects one candidate at a time; no full session, JSON cache or model is loaded.
"""
from datetime import date, datetime, timedelta, timezone
import json
import re
import sqlite3
from contextlib import closing
from typing import Literal, get_args

LOCAL_TZ = timezone(timedelta(hours=8))
_ISO_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')

MessageSearchType = Literal['all', 'text', 'image', 'voice', 'card', 'event', 'tool',
                            'card_post', 'card_music', 'card_long_text', 'card_other']
TYPE_LABELS = {'text': '纯文字', 'image': '图片', 'voice': '语音', 'card': '小卡片',
               'event': '事件／通知', 'tool': '工具记录',
               'card_post': '帖子', 'card_music': '音乐', 'card_long_text': '长文',
               'card_other': '其他卡片'}
COLUMNS = ('role', 'content', 'event_type', 'images', 'voice_attachment', 'long_text_card', 'tool_calls')
# Only fields rendered by cards. IDs, paths, base64, provider parameters and
# arbitrary extra_data are deliberately not searchable or returned as snippets.
CARD_FIELDS = ('title', 'body', 'artist', 'track_preview', 'report_summary', 'summary',
               'text', 'description', 'name', 'category', 'comment', 'reason', 'brief',
               'plan', 'completion_label', 'k_impression', 'first_impression',
               'favorite', 'concern', 'suggestion', 'occasion', 'visual_description',
               'lyrics_excerpt', 'melody_summary', 'comment_draft')
CARD_CONTAINERS = ('items', 'review', 'intent', 'evidence', 'artifacts')
EVENT_FIELDS = {'workshop': ('title', 'summary', 'reason', 'plan', 'brief')}
SOCIAL_TOOLS = {'manage_social_feed', '💌 打开了朋友圈', '💭 逛朋友圈', '逛朋友圈', '打开了朋友圈', '打开了共域'}

def _json(value, kind):
    if isinstance(value, kind):
        return value
    if not value:
        return kind()
    try:
        parsed = json.loads(value or 'null')
        return parsed if isinstance(parsed, kind) else kind()
    except (ValueError, TypeError, RecursionError):
        return kind()

def _card_text(value, depth=0):
    if depth > 6:
        return
    if isinstance(value, list):
        for item in value:
            yield from _card_text(item, depth + 1)
    elif isinstance(value, dict):
        for key in CARD_FIELDS:
            text = value.get(key)
            if isinstance(text, str) and text.strip():
                yield text
        for key in CARD_CONTAINERS:
            yield from _card_text(value.get(key), depth + 1)

def project_message(role, content, event_type, images, voice_attachment, long_text_card, tool_calls):
    types = set()
    sections = []

    def add(source, value):
        if isinstance(value, str) and value.strip():
            sections.append((source, value))
    if role in ('event', 'notification') or event_type:
        types.add('event')
    pictures = _json(images, list)
    if pictures:
        types.add('image')
        for picture in pictures:
            if isinstance(picture, dict):
                add('图片名称', picture.get('filename'))
    voice = _json(voice_attachment, dict)
    if voice:
        types.add('voice')
        add('语音文字', voice.get('text'))
    card = _json(long_text_card, dict)
    if card:
        types.add('card')
        kind = card.get('kind')
        types.add({'xhs': 'card_post', 'music': 'card_music',
                   None: 'card_long_text', '': 'card_long_text'}.get(kind if isinstance(kind, str) or kind is None else 'unknown', 'card_other'))
        for text in _card_text(card):
            add('卡片内容', text)
    for call in _json(tool_calls, list):
        if not isinstance(call, dict):
            continue
        tool = call.get('tool') or call.get('name')
        if not tool:
            continue
        extra = call.get('extra_data') if isinstance(call.get('extra_data'), dict) else {}
        specialized = tool in ('send_voice', 'ambient_event_link', 'band_touch')
        if tool == 'send_voice':
            types.add('voice')
            add('语音文字', extra.get('voice_text'))
        if extra.get('music_card') or extra.get('xhs_post_card') or extra.get('attachment_kind') == 'music':
            specialized = True
            types.add('card')
            if extra.get('music_card') or extra.get('attachment_kind') == 'music':
                types.add('card_music')
            if extra.get('xhs_post_card'):
                types.add('card_post')
            for payload in ('music_card', 'xhs_post_card'):
                for text in _card_text(extra.get(payload)):
                    add('卡片内容', text)
            add('卡片附言', extra.get('user_text'))
        if extra.get('xhs_comment') is True:
            specialized = True
            types.add('card')
            types.add('card_post')
        for payload, fields in EVENT_FIELDS.items():
            if isinstance(extra.get(payload), dict):
                specialized = True
                types.add('event')
                for field in fields:
                    add('事件内容', extra[payload].get(field))
                source_key = {}.get(payload)
                sources = extra[payload].get(source_key, []) if source_key else []
                for source in sources if isinstance(sources, list) else []:
                    if isinstance(source, dict):
                        for field in ('content', 'sender_display_name', 'entity_name', 'speaker'):
                            add('事件来源', source.get(field))
                if payload == 'workshop':
                    for text in _card_text(extra[payload].get('artifacts')):
                        add('作品内容', text)
        if tool in SOCIAL_TOOLS:
            types.add('tool')
            add('工具记录', '打开了共域')
        elif not specialized and (role == 'assistant' or event_type in ('wander_activity', 'tool_event')):
            types.add('tool')
            add('工具记录', call.get('description'))
            if tool != 'eyes' and (not extra.get('memory_experience')):
                add('工具结果', call.get('result'))
    add('正文', content)
    if not types:
        types.add('text')
    return ([kind for kind in TYPE_LABELS if kind in types], sections)

def _snippet(sections, query, types):
    selected = next(((label, text) for label, text in sections if query and query in text.lower()), None)
    label, text = selected or (sections[0] if sections else ('消息类型', ' · '.join((TYPE_LABELS[kind] for kind in types))))
    hit = text.lower().find(query) if query else 0
    start = max(0, hit - 35)
    end = min(len(text), start + max(120, len(query) + 70))
    return (('…' if start else '') + text[start:end].replace('\n', ' ').replace('\r', ' ') + ('…' if end < len(text) else ''), label)

def parse_search_date_range(date_from: str = '', date_to: str = '') -> tuple[date | None, date | None]:
    """Validate optional YYYY-MM-DD bounds for message search."""
    def _parse_one(raw: str, label: str) -> date | None:
        text = (raw or '').strip()
        if not text:
            return None
        if not _ISO_DATE_RE.match(text):
            raise ValueError(f'{label}格式应为 YYYY-MM-DD')
        try:
            return date.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f'{label}格式应为 YYYY-MM-DD') from exc

    start = _parse_one(date_from, '开始日期')
    end = _parse_one(date_to, '结束日期')
    if start is not None and end is not None and start > end:
        raise ValueError('开始日期不能晚于结束日期')
    return start, end


def _message_local_date(timestamp: str) -> date | None:
    """Resolve persisted mixed-offset ISO timestamps into local (+08:00) calendar dates."""
    if not isinstance(timestamp, str):
        return None
    text = timestamp.strip()
    if not text:
        return None
    normalized = f'{text[:-1]}+00:00' if text.endswith('Z') else text
    try:
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is not None:
            return dt.astimezone(LOCAL_TZ).date()
        return dt.date()
    except ValueError:
        prefix = text[:10]
        if _ISO_DATE_RE.match(prefix):
            try:
                return date.fromisoformat(prefix)
            except ValueError:
                return None
        return None


def search_messages(db_path, session_id, query='', limit=50, before_ts='', before_row_id=0,
                    message_type='all', date_from='', date_to=''):
    if message_type not in get_args(MessageSearchType):
        raise ValueError('不支持的消息类型')
    query = query.strip().lower()
    start_date, end_date = parse_search_date_range(date_from, date_to)
    if not query and message_type == 'all' and start_date is None and end_date is None:
        raise ValueError('请输入关键词、选择消息类型或指定日期')
    limit = max(1, min(int(limit), 50))
    try:
        from workshop.privacy import private_workshop_index, redact_search_fields
        private_idx = private_workshop_index()
    except Exception:
        private_idx = {}
        redact_search_fields = lambda _mid, _role, content, _et, tool_calls, _idx: (content, tool_calls)

    def matches(timestamp, message_id, *values):
        if start_date is not None or end_date is not None:
            msg_date = _message_local_date(timestamp)
            if msg_date is None:
                return 0
            if start_date is not None and msg_date < start_date:
                return 0
            if end_date is not None and msg_date > end_date:
                return 0
        role, content, event_type, images, voice_attachment, long_text_card, tool_calls = values
        content, tool_calls = redact_search_fields(message_id, role, content, event_type, tool_calls, private_idx)
        values = (role, content, event_type, images, voice_attachment, long_text_card, tool_calls)
        if message_type == 'all' and not query:
            return 1
        if message_type == 'all' and query and (query in (content or '').lower()):
            return 1
        if message_type == 'event' and (not query) and (role in ('event', 'notification') or event_type):
            return 1
        types, sections = project_message(*values)
        return int((message_type == 'all' or message_type in types) and (not query or any((query in text.lower() for _, text in sections))))
    with closing(sqlite3.connect(db_path, timeout=10)) as conn:
        conn.row_factory = sqlite3.Row
        conn.create_function('chat_search_match', len(COLUMNS) + 2, matches, deterministic=True)
        where = "session_id=? AND role IN ('user','assistant','event','notification','system','parallel_summary') AND COALESCE(message_id,'')<>''"
        params = [session_id]
        # Coarse indexed bounds include UTC offsets crossing midnight into +08:00.
        if start_date is not None:
            where += ' AND timestamp >= ?'
            params.append((start_date - timedelta(days=1)).isoformat())
        if end_date is not None:
            where += ' AND timestamp < ?'
            params.append((end_date + timedelta(days=2)).isoformat())
        if before_ts and before_row_id > 0:
            where += ' AND (timestamp < ? OR (timestamp = ? AND id < ?))'
            params.extend([before_ts, before_ts, before_row_id])
        columns = ','.join(COLUMNS)
        rows = conn.execute(f'SELECT id,message_id,timestamp,{columns} FROM conversation_messages WHERE {where} AND chat_search_match(timestamp,message_id,{columns}) ORDER BY timestamp DESC,id DESC LIMIT ?', (*params, limit + 1)).fetchall()
    has_more = len(rows) > limit
    items = []
    for row in rows[:limit]:
        role = row['role']
        content, tool_calls = redact_search_fields(
            row['message_id'], role, row['content'], row['event_type'], row['tool_calls'], private_idx,
        )
        types, sections = project_message(
            role, content, row['event_type'], row['images'], row['voice_attachment'], row['long_text_card'], tool_calls,
        )
        snippet, source = _snippet(sections, query, types)
        items.append({'id': row['message_id'], 'role': row['role'], 'timestamp': row['timestamp'], 'types': types, 'snippet': snippet, 'snippet_source': source})
    last = rows[limit - 1] if has_more else None
    return {'items': items, 'has_more': has_more, 'next_cursor': {'timestamp': last['timestamp'], 'row_id': last['id']} if last else None}
