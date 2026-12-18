"""Count persisted dialogue at or after one topic boundary, without inspecting IDs."""
import sqlite3
from contextlib import closing

from message_roles import is_ui_only_role
from time_utils import parse_ts

# Resend projections carry one boolean instead of copying dialogue into Python.
# SQLite trim defaults to the ASCII space; match Python's str.strip().
_WHITESPACE = '\t\n\v\f\r\x1c\x1d\x1e\x1f \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000'
HAS_TEXT_SQL = "trim(content, char(" + ",".join(str(ord(ch)) for ch in _WHITESPACE) + ")) <> ''"


def count_topic_messages(rows, start_time):
    """Rows contain (role, timestamp, has_text); each user message opens one round."""
    start = parse_ts(start_time)
    if start.year == 1:
        return 0, 0
    messages = rounds = 0
    for role, timestamp, has_text in rows:
        if is_ui_only_role(role) or (role == 'assistant' and not has_text):
            continue
        if parse_ts(timestamp) >= start:
            messages += 1
            rounds += role == 'user'
    return messages, rounds

# The historical status calculation uses the same latest 10,000 rows as
# ConversationManager._load_messages_from_v2, including legacy clock formats.
def read_topic_counts(session_id, start_time):
    from event_chronicle import get_global_chronicle
    with closing(sqlite3.connect(get_global_chronicle().db_path, timeout=10)) as conn:
        rows = conn.execute(
            f"SELECT role,timestamp,CASE WHEN role='assistant' THEN {HAS_TEXT_SQL} ELSE 1 END "
            "FROM conversation_messages WHERE session_id=? ORDER BY timestamp DESC,id DESC LIMIT 10000",
            (session_id,),
        )
        return count_topic_messages(rows, start_time)


def topic_history_shape(session_id, current_id):
    """Only the window length and presence of another message affect topic transitions."""
    from event_chronicle import get_global_chronicle
    with closing(sqlite3.connect(get_global_chronicle().db_path, timeout=10)) as conn:
        size, other = conn.execute(
            "SELECT COUNT(*), MAX(COALESCE(NULLIF(message_id,''), 'msg_' || timestamp) != ?) "
            "FROM (SELECT message_id,timestamp FROM conversation_messages WHERE session_id=? "
            "ORDER BY timestamp DESC,id DESC LIMIT 10000)", (current_id, session_id),
        ).fetchone()
    return size, bool(other)


def recalculate_after_message_mutation(chronicle, session_id):
    """Recount after a timeline mutation using the last-10k/clock rules, without bodies.

    Return False only for legacy sessions lacking the authoritative topic row;
    the caller retains the existing legacy migration path for those sessions.
    """
    with chronicle._lock, closing(sqlite3.connect(chronicle.db_path, timeout=10)) as conn, conn:
        conn.row_factory = sqlite3.Row
        state = conn.execute('SELECT * FROM topic_state WHERE session_id=?', (session_id,)).fetchone()
        if state is None:
            return False
        if not conn.execute('SELECT 1 FROM conversation_messages WHERE session_id=? LIMIT 1', (session_id,)).fetchone():
            from datetime import datetime
            conn.execute("UPDATE topic_state SET message_count=0,round_count=0,drift_detection_start=0,"
                         "is_active=0,start_time='',last_message_role='',last_activity_time=? WHERE session_id=?",
                         (datetime.now().isoformat(), session_id))
            return True
        if not state['is_active'] or not state['start_time']:
            return True
        rows = conn.execute(f"SELECT role,timestamp,CASE WHEN role='assistant' THEN {HAS_TEXT_SQL} ELSE 1 END AS has_text "
                            "FROM conversation_messages WHERE session_id=? "
                            "ORDER BY timestamp DESC,id DESC LIMIT 10000", (session_id,)).fetchall()
        count, rounds = count_topic_messages(rows, state['start_time'])
        conn.execute('UPDATE topic_state SET message_count=?,round_count=?,drift_detection_start=0,'
                     'is_active=?,start_time=?,last_message_role=?,last_activity_time=? WHERE session_id=?',
                     (count, rounds, state['is_active'] if count else 0,
                      state['start_time'] if count else '', state['last_message_role'] if count else '',
                      rows[0]['timestamp'] if rows else state['last_activity_time'], session_id))
    return True
