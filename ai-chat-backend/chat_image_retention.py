"""Materialize recent private-chat attachments for one incoming user turn."""
import asyncio
import logging
import sqlite3
from contextlib import closing
from pathlib import Path

from behavior_scheduler.bookshelf_images import _attachments, _pixels, _STATIC, load_source_images

logger = logging.getLogger(__name__)


def read_original_chat_images(db_path, session_id, message_ids, *, static_root=_STATIC):
    """Resolve the actual original-message hits and keep missing-file notes with their source."""
    if not session_id or not message_ids:
        return [], ''
    try:
        result = load_source_images(message_ids, db_path=db_path, session_id=session_id,
                                    chat_root=static_root / 'chat_images',
                                    generated_root=static_root / 'generated_images')
    except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
        logger.warning('Recalled chat attachments unavailable: %s', type(exc).__name__)
        return [], ''
    notes = [f"{item['timestamp']} 原消息 #{item['message_id']} · 附件{item['ordinal']}（附图：图片已过期）"
             for item in result['missing_files']]
    return result['images'], '\n'.join(notes)


def read_retained_images(db_path, session_id, current_id, turns, *, static_root=_STATIC, already_loaded=()):
    if not session_id or not current_id or not turns:
        return []
    with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        current = db.execute(
            "SELECT id,timestamp FROM conversation_messages WHERE session_id=? AND message_id=? AND role='user'",
            (session_id, current_id),
        ).fetchone()
        if current is None:
            return []
        # Count real user messages; standalone UI actions have role=user in older history.
        earliest = db.execute("""
            SELECT id,timestamp FROM conversation_messages
            WHERE session_id=? AND id<? AND role='user' AND COALESCE(event_type,'') NOT LIKE 'ui_action:%'
            ORDER BY id DESC LIMIT 1 OFFSET ?
        """, (session_id, current['id'], turns - 1)).fetchone()
        rows = db.execute("""
            SELECT message_id, timestamp, role, images, tool_calls FROM conversation_messages
            WHERE session_id=? AND id>=? AND id<? AND (role='user' AND length(images)>2)
            ORDER BY id
        """, (session_id, earliest['id'] if earliest else 0, current['id'])).fetchall()

    images = []
    seen = set()
    for row in rows:
        for url, kind, attachment_id, ordinal in _attachments(row):
            is_upload = kind == 'upload'
            if (is_upload != (row['role'] == 'user') or not isinstance(url, str) or url in seen
                    or (row['message_id'], url) in already_loaded):
                continue
            folder = 'chat_images' if is_upload else 'generated_images'
            try:
                pixels, digest = _pixels(url, static_root / folder, f'/static/{folder}/')
            except (ValueError, OSError, SyntaxError):
                continue
            seen.add(url)
            origin = '人类伙伴发送' if is_upload else 'AI生成'
            images.append({
                'source_key': f'retained_image_{len(images) + 1}',
                'label': f'历史附件｜{row["timestamp"]}｜{origin}｜附件{ordinal}（此前消息的画面）',
                'image_url': pixels,
                **({'attachment': {'origin': origin, 'historical': True, 'url': url, 'sha256': digest,
                                   'session_id': session_id, 'message_id': row['message_id'],
                                   'generation_id': attachment_id}} if not is_upload else {}),
            })
    return images


async def images_for_turn(session_id, current_id, recalled_images=()):
    from event_chronicle import get_global_chronicle
    from settings_manager import SettingsReadError, get_setting

    def load():
        turns = get_setting('imageRetentionTurns')
        if type(turns) is not int or not 0 < turns <= 20:
            return []
        loaded = {(image['message_id'], image['attachment']['url']) for image in recalled_images}
        return read_retained_images(get_global_chronicle().db_path, session_id, current_id, turns,
                                    already_loaded=loaded)

    try:
        recent = await asyncio.to_thread(load)
    except (OSError, sqlite3.Error, SettingsReadError) as exc:
        logger.warning('Chat image retention unavailable: %s', type(exc).__name__)
        recent = []
    return [*recalled_images, *recent]
