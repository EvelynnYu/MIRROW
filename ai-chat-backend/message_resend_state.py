"""Small SQL projections needed by a replacement, without loading chat bodies."""
import sqlite3
from contextlib import closing
from pathlib import Path

from topic_message_counts import count_topic_messages
from time_utils import parse_ts


def unreferenced_open_tail(conn, chronicle, session_id, target, removed, active_date):
    """Conservative fast-path admission from clocks/IDs, never message bodies."""
    state = conn.execute('SELECT * FROM topic_state WHERE session_id=?', (session_id,)).fetchone()
    if not state or not state['is_active'] or not state['start_time']:
        return False
    if parse_ts(target['timestamp']) < parse_ts(state['start_time']):
        return False
    from scene_manager.scene import configured_gap_minutes
    gap_seconds = configured_gap_minutes() * 60
    previous_user = None
    for row in removed:
        if row['active_date'] != active_date or row['role'] == 'divider':
            return False
        if row['role'] == 'user':
            stamp = parse_ts(row['timestamp'])
            if previous_user is not None and (stamp - previous_user).total_seconds() > gap_seconds:
                return False
            previous_user = stamp
    ids = [row['message_id'] for row in removed if row['message_id']]
    try:
        from memory_v2.source_lifecycle import configured_memory_v2_paths
        for path in configured_memory_v2_paths():
            with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=2)) as db:
                for offset in range(0, len(ids), 500):
                    part = ids[offset:offset + 500]
                    slots = ','.join('?' for _ in part)
                    # Even an unfinished encoding manifest is enough to retain
                    # the established invalidation path.
                    for table in ('event_sources', 'encoding_batch_sources'):
                        if db.execute(f'SELECT 1 FROM {table} WHERE message_id IN ({slots}) LIMIT 1', part).fetchone():
                            return False
        cache = Path(chronicle.db_path).parent / 'scene_digests.db'
        if cache.is_file():
            with closing(sqlite3.connect(cache.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)) as db:
                for offset in range(0, len(ids), 500):
                    part = ids[offset:offset + 500]
                    slots = ','.join('?' for _ in part)
                    for column in ('sources', 'context_sources'):
                        if db.execute(f'SELECT 1 FROM scene_encodings e,json_each(e.{column}) r '
                                      f'WHERE e.active_date=? AND json_extract(r.value,\'$.message_id\') IN ({slots}) LIMIT 1',
                                      (active_date, *part)).fetchone():
                            return False
    except (OSError, sqlite3.Error, ValueError):
        return False  # Unknown coverage is not permission to skip invalidation.
    return True


def adjust_open_topic(conn, session_id, removed, replacement_timestamp):
    """The open topic keeps its date/start; adjust only removed/inserted counts."""
    state = conn.execute('SELECT * FROM topic_state WHERE session_id=?', (session_id,)).fetchone()
    count, rounds = count_topic_messages(
        ((r['role'], r['timestamp'], r['has_text']) for r in removed), state['start_time'])
    conn.execute('UPDATE topic_state SET message_count=?,round_count=?,last_activity_time=?,drift_detection_start=0 WHERE session_id=?',
                 (max(0, state['message_count'] - count) + 1,
                  max(0, state['round_count'] - rounds) + 1,
                  replacement_timestamp, session_id))
