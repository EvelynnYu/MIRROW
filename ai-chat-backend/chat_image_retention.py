"""Read source-bound images from the current local session."""
import logging
import sqlite3

from behavior_scheduler.bookshelf_images import _STATIC, load_source_images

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
