"""Regenerate the reply to an existing user message, with one durable dispatch per operation."""
import asyncio
import hashlib
import json
import logging
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel, Field
from event_chronicle import _pending_attachment_ids
from message_mutation_effects import (
    _affect_invalidate_sources, _cancel_pending_attachments, _delete_memory_recall_traces,
    _delete_message_attachments, _is_persistent_ui_notification, _reconcile_memory_v2_sources,
    _restore_main_chat_feed_announcements,
)
from message_resend import run_message_mutation
from message_resend_payload import message_from_row, removed_image_urls, validate_message_files, validate_resend_action
from scene_manager.scene import repair_session_scenes
from topic_message_counts import recalculate_after_message_mutation
from message_resend_state import unreferenced_open_tail
from topic_message_counts import HAS_TEXT_SQL

logger = logging.getLogger(__name__)


class RegenerateReplyRequest(BaseModel):
    """Replace only the reply tail owned by an unchanged current user turn."""
    session_id: str = Field(min_length=1, max_length=200)
    user_message_id: str = Field(min_length=1, max_length=200)
    operation_id: str = Field(min_length=1, max_length=200)
    tail_message_id: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1)


def regenerate_reply_tail(chronicle, request: RegenerateReplyRequest, image_root=None) -> dict:
    """Atomically retain a user row while removing its later replaceable tail."""
    with chronicle._lock, closing(sqlite3.connect(chronicle.db_path, timeout=10)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('''CREATE TABLE IF NOT EXISTS conversation_regenerations (
            operation_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, source_id TEXT NOT NULL,
            tail_id TEXT NOT NULL, receipt_json TEXT NOT NULL, reconciled INTEGER NOT NULL DEFAULT 0,
            dispatched INTEGER NOT NULL DEFAULT 0)''')
        if request.operation_id == request.user_message_id:
            raise ValueError('请选择一个新的生成操作编号')
        previous = conn.execute('SELECT * FROM conversation_regenerations WHERE operation_id=?',
                                (request.operation_id,)).fetchone()
        if previous:
            if (previous['session_id'], previous['source_id'], previous['tail_id']) != (
                    request.session_id, request.user_message_id, request.tail_message_id):
                raise ValueError('重新生成请求已变化，请保留当前聊天记录')
            saved = conn.execute('SELECT * FROM conversation_messages WHERE session_id=? AND message_id=? AND role=?',
                                 (request.session_id, request.user_message_id, 'user')).fetchone()
            if not saved:
                raise ValueError('原消息已变化，请刷新后重试')
            if saved['content'] != request.content:
                raise ValueError('原消息已修改，请刷新后重试')
            if previous['dispatched'] or not is_current(conn, previous):
                raise ValueError('本次重新生成已结束或已有更新，请刷新聊天记录')
            return {**json.loads(previous['receipt_json']), 'reconciled': bool(previous['reconciled']),
                    'message': message_from_row(saved)}
        target = conn.execute('SELECT * FROM conversation_messages WHERE session_id=? AND message_id=? AND role=?',
                              (request.session_id, request.user_message_id, 'user')).fetchone()
        if not target:
            raise ValueError('原消息已变化，请刷新后重试')
        if target['content'] != request.content:
            raise ValueError('原消息已修改，请刷新后重试')
        validate_resend_action(dict(target))
        if image_root is not None:
            validate_message_files(message_from_row(target), image_root)
        rows = conn.execute(f'''SELECT id,message_id,role,timestamp,active_date,event_type,tool_calls,images,{HAS_TEXT_SQL} AS has_text
                                FROM conversation_messages WHERE session_id=? AND (timestamp>? OR (timestamp=? AND id>?))
                                ORDER BY timestamp,id''',
                            (request.session_id, target['timestamp'], target['timestamp'], target['id'])).fetchall()
        removable = [row for row in rows if not _is_persistent_ui_notification(dict(row))]
        if any(row['role'] == 'user' or row['role'] == 'divider' for row in rows):
            raise ValueError('聊天已进入下一轮，请刷新后再重新生成')
        semantic = [row for row in removable if row['role'] in ('user', 'assistant')]
        current_tail = semantic[-1]['message_id'] if semantic else target['message_id']
        if current_tail != request.tail_message_id:
            raise ValueError('聊天已更新，请刷新后再重新生成')
        open_tail = unreferenced_open_tail(conn, chronicle, request.session_id, target, removable, target['active_date'])
        conn.executemany('DELETE FROM conversation_messages WHERE id=?', [(row['id'],) for row in removable])
        receipt = {
            'open_tail': open_tail,
            'source_hash': hashlib.sha256(target['content'].encode()).hexdigest(),
            'deleted_message_ids': [row['message_id'] for row in removable if row['message_id']],
            'affected_event_types': sorted({row['event_type'] for row in removable if row['role'] == 'event' and row['event_type']}),
            'active_dates': sorted({row['active_date'] for row in removable if row['active_date']}),
            'pending_attachments': _pending_attachment_ids(removable),
        }
        repair_session_scenes(conn, request.session_id, target['timestamp'], receipt['active_dates'])
        receipt['_images'] = removed_image_urls(removable, message_from_row(target))
        # After a crash a fresh explicit attempt must finish any committed cleanup.
        prior = conn.execute('SELECT receipt_json,reconciled FROM conversation_regenerations WHERE session_id=? AND source_id=? '
                             'ORDER BY rowid DESC LIMIT 1', (request.session_id, request.user_message_id)).fetchone()
        if prior and not prior['reconciled']:
            old = json.loads(prior['receipt_json'])
            for key in ('deleted_message_ids', 'affected_event_types'):
                receipt[key] = list(dict.fromkeys(old[key] + receipt[key]))
            receipt['_images'] += old['_images']
            for kind, ids in old['pending_attachments'].items():
                receipt['pending_attachments'].setdefault(kind, []).extend(ids)
            receipt['open_tail'] &= old.get('open_tail', False)
        conn.execute('INSERT INTO conversation_regenerations (operation_id,session_id,source_id,tail_id,receipt_json) VALUES (?,?,?,?,?)',
                     (request.operation_id, request.session_id, request.user_message_id, request.tail_message_id, json.dumps(receipt)))
        return {**receipt, 'reconciled': False, 'message': message_from_row(target)}


def mark_regeneration_reconciled(chronicle, operation_id: str):
    with chronicle._lock, closing(sqlite3.connect(chronicle.db_path, timeout=10)) as conn, conn:
        conn.execute('UPDATE conversation_regenerations SET reconciled=1 WHERE operation_id=?', (operation_id,))


def is_current(conn, receipt):
    """Only the newest acceptance can answer the still-current unchanged user row."""
    latest = conn.execute('SELECT operation_id FROM conversation_regenerations WHERE session_id=? AND source_id=? '
                          'ORDER BY rowid DESC LIMIT 1', (receipt['session_id'], receipt['source_id'])).fetchone()
    tail = conn.execute("SELECT message_id,role,content FROM conversation_messages WHERE session_id=? "
                        "AND role IN ('user','assistant','divider') ORDER BY timestamp DESC,id DESC LIMIT 1",
                        (receipt['session_id'],)).fetchone()
    return (latest and latest[0] == receipt['operation_id'] and tail and tail['role'] == 'user'
            and tail['message_id'] == receipt['source_id']
            and hashlib.sha256(tail['content'].encode()).hexdigest() == json.loads(receipt['receipt_json'])['source_hash'])


def read_regeneration_receipt(chronicle, session_id, source_id, operation_id):
    with closing(sqlite3.connect(Path(chronicle.db_path).resolve().as_uri() + '?mode=ro', uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('BEGIN')
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='conversation_regenerations'").fetchone():
            return None
        row = conn.execute('SELECT * FROM conversation_regenerations WHERE operation_id=? AND session_id=? '
                           'AND source_id=? AND reconciled=1 AND dispatched=0', (operation_id, session_id, source_id)).fetchone()
        if not row or not is_current(conn, row):
            return None
        message = conn.execute('SELECT * FROM conversation_messages WHERE session_id=? AND message_id=?',
                               (session_id, source_id)).fetchone()
        saved = json.loads(row['receipt_json'])
        return {'accepted': True, 'message': message_from_row(message), 'operation_id': operation_id,
                'deleted_message_ids': saved['deleted_message_ids'], 'affected_event_types': saved['affected_event_types']}


def claim_regeneration_dispatch(operation_id, session_id, source_id, *, chronicle=None) -> bool:
    if chronicle is None:
        from event_chronicle import get_global_chronicle
        chronicle = get_global_chronicle()
    with chronicle._lock, closing(sqlite3.connect(chronicle.db_path, timeout=10)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT * FROM conversation_regenerations WHERE operation_id=? AND session_id=? '
                           'AND source_id=? AND reconciled=1 AND dispatched=0', (operation_id, session_id, source_id)).fetchone()
        if not row or not is_current(conn, row):
            return False
        conn.execute('UPDATE conversation_regenerations SET dispatched=1 WHERE operation_id=?', (operation_id,))
        return True


async def accept_regeneration(request: RegenerateReplyRequest):
    return await run_message_mutation(request, _accept_regeneration_locked)


async def _accept_regeneration_locked(request):
    from event_chronicle import get_global_chronicle
    from session_manager import get_global_session_manager
    try:
        manager = get_global_session_manager()
        if not manager or not await manager.get_session_metadata(request.session_id):
            raise HTTPException(404, '会话不存在')
        chronicle = get_global_chronicle()
        runtime = sys.modules.get('main') or sys.modules.get('__main__')
        image_root = getattr(runtime, 'CHAT_IMAGE_DIR', Path(__file__).parent / 'static' / 'chat_images')
        result = await asyncio.to_thread(regenerate_reply_tail, chronicle, request, image_root)
        ids = result['deleted_message_ids']
        await manager.replace_messages(request.session_id, ids, result['message'], preserve_existing=True)
        if not result['reconciled']:
            _cancel_pending_attachments(result['pending_attachments'])
            await asyncio.to_thread(_affect_invalidate_sources, ids, reason='revoke')
            if not result['open_tail']:
                await asyncio.to_thread(_reconcile_memory_v2_sources, ids, mutation='revoke', refresh_read_model=False)
            await asyncio.to_thread(_delete_memory_recall_traces, ids)
            await asyncio.to_thread(_delete_message_attachments, result.get('_images', []))
            await _restore_main_chat_feed_announcements(request.user_message_id)
            if not await asyncio.to_thread(recalculate_after_message_mutation, chronicle, request.session_id):
                from summary import topic_state_machine
                await topic_state_machine.recalculate_topic_status(request.session_id)
            await asyncio.to_thread(mark_regeneration_reconciled, chronicle, request.operation_id)
        return {'accepted': True, 'message': result['message'], 'operation_id': request.operation_id,
                'deleted_message_ids': ids, 'affected_event_types': result['affected_event_types']}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception('重新生成事务未确认')
        raise HTTPException(503, '重新生成结果暂未确认，请刷新后核对') from exc
