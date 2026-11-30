"""Find short exchanges using multiple quoted clues and recorded reply identities."""
from contextlib import closing
import sqlite3
from zoneinfo import ZoneInfo

from memory_v2.trace_store import default_trace_db_path
from time_utils import parse_ts, TIMEZONE

from .base_tool import ToolResult, ToolStatus
from .bookshelf_images import _attachments
from .recall_original import _matching_originals, _open_originals, _original_hit, _spoken_text


def _origin_query(db):
    # Older archives can supply literal matches without any turn receipts.
    try:
        db.execute("ATTACH DATABASE ? AS turns", (default_trace_db_path().as_uri() + '?mode=ro',))
        tables = {r[0] for r in db.execute("SELECT name FROM turns.sqlite_master WHERE type='table'")}
    except sqlite3.OperationalError:
        return ''
    if 'memory_recall_traces' not in tables:
        return ''
    query = """SELECT user_message_id FROM turns.memory_recall_traces
               WHERE session_id=:session AND assistant_message_id=:reply"""
    if 'memory_recall_message_bindings' in tables:
        query += """ UNION SELECT t.user_message_id FROM turns.memory_recall_message_bindings b
                     JOIN turns.memory_recall_traces t ON t.trace_id=b.trace_id
                     WHERE t.session_id=:session AND b.message_id=:reply"""
    return query


def _reply_origin(db, query, reply):
    if not query or reply['role'] != 'assistant':
        return None
    ids = {r[0] for r in db.execute(query, {'session': reply['session_id'], 'reply': reply['message_id']}) if r[0]}
    if len(ids) != 1:
        return None
    row = db.execute("""SELECT * FROM conversation_messages WHERE session_id=? AND message_id=? AND role='user'
                        AND (local_stamp(timestamp),rowid)<(local_stamp(?),?)""",
                     (reply['session_id'], ids.pop(), reply['timestamp'], reply['original_rowid'])).fetchone()
    if row is None:
        return None
    text = _spoken_text(row)
    has_image = any(_attachments(row))
    if text is not None and (text or has_image):
        return row, parse_ts(row['timestamp']).astimezone(ZoneInfo(TIMEZONE)), text, has_image
    return None


def _render(hit, origin=False):
    mid, stamp, role, excerpt, has_image = hit
    label = '人类伙伴' if role == 'user' else 'AI'
    if origin:
        label = '这句回复对应的人类伙伴原话'
    attachment = '〔有附图〕' if has_image else ''
    return f'{stamp} {label}（#{mid}）{attachment}\n{excerpt or "〔附图消息〕"}'


def read_matching_turns(session_id, current_id, clues, *, role, earliest, limit):
    # Keep only the best visible groups. A later single-clue repetition must
    # not crowd an older exchange where both people supplied different clues.
    groups = {}
    folded = tuple(clue.casefold() for clue in clues)
    with closing(_open_originals()) as db:
        query = _origin_query(db)
        matches = _matching_originals(db, session_id, current_id, clues, role=role, earliest=earliest)
        for order, item in enumerate(matches):
            row, _, body, _ = item
            origin = _reply_origin(db, query, row)
            texts = [body.casefold()]
            if origin and not role:
                texts.append(origin[2].casefold())
            score = sum(any(clue in text for text in texts) for clue in folded)
            rank = (-score, order)
            key = origin[0]['message_id'] if origin else row['message_id']
            if key in groups and groups[key][0] <= rank:
                continue
            hit = _original_hit(*item, clues, 420)
            parent = _original_hit(*origin, clues, 300) if origin else None
            groups[key] = (rank, hit, parent)
            if len(groups) > limit:
                del groups[max(groups, key=lambda k: groups[k][0])]
            if len(groups) == limit and all(g[0][0] == -len(clues) for g in groups.values()):
                break

    parts, ids = [], []
    for _, hit, parent in sorted(groups.values()):
        text = _render(hit)
        ids.append(hit[0])
        if parent:
            text += '\n' + _render(parent, origin=True)
            ids.append(parent[0])
        parts.append(text)
    if parts:
        parts.append('要重看某一条或它的附图，可以用「查原话 #消息编号」。')
    return ToolResult(ToolStatus.SUCCESS, '\n\n'.join(parts) or '当前对话中没有找到符合这些线索的原消息。',
                      extra_data={'memory_v2_search': {'source': 'conversation', 'status': 'recalled' if ids else 'no_hits',
                                  'selected_source_message_ids': list(dict.fromkeys(ids)), 'image_source_message_ids': []}})
