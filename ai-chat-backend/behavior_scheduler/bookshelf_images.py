"""Read existing local image attachments for sources selected by deep recall.

No image index or history rewrite. Pixels are transient tool output, consumed
by the shared visual dialogue boundary; metadata keeps the historical origin.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import sqlite3
import stat
from contextlib import closing
from pathlib import Path


_STATIC = Path(__file__).resolve().parents[1] / 'static'
_MAX_FILE_BYTES = 20 * 1024 * 1024


def _items(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return []
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _attachments(row):
    for index, item in enumerate(_items(row['images']), 1):
        yield item.get('url'), 'upload', str(item.get('id') or index), index
    for index, call in enumerate(_items(row['tool_calls']), 1):
        extra = call.get('extra_data')
        if call.get('tool') == 'generate_image' and isinstance(extra, dict):
            from .image_versions import retained_picture
            picture = extra if extra.get('attachment_status') == 'ready' else retained_picture(extra)
            if picture:
                yield picture.get('image_url'), 'generated', str(picture.get('generation_id') or ''), index


def _pixels(url, directory, prefix):
    if not isinstance(url, str) or not url.startswith(prefix):
        raise ValueError('unsupported_attachment')
    name = url[len(prefix):]
    if not name or any(char in name for char in ('/', '\\', ':', '?', '#', '\0')) or '..' in name:
        raise ValueError('invalid_attachment')
    directory = Path(directory).resolve()
    path = (directory / name).resolve()
    if path.parent != directory:
        raise ValueError('invalid_attachment')
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError('invalid_attachment')
    with path.open('rb') as stream:
        raw = stream.read(_MAX_FILE_BYTES + 1)
    if not raw or len(raw) > _MAX_FILE_BYTES:
        raise ValueError('attachment_size')
    from PIL import Image
    try:
        with Image.open(io.BytesIO(raw)) as image:
            mime = Image.MIME.get(image.format)
            if mime not in {'image/png', 'image/jpeg', 'image/webp', 'image/gif'}:
                raise ValueError('unsupported_image')
            if image.width * image.height > 40_000_000:
                raise ValueError('image_dimensions')
            image.load()
    except Image.DecompressionBombError as exc:
        raise ValueError('image_dimensions') from exc
    return f'data:{mime};base64,{base64.b64encode(raw).decode("ascii")}', hashlib.sha256(raw).hexdigest()


def load_source_images(message_ids, *, db_path=None, chat_root=None, generated_root=None, max_images=8,
                       session_id=None):
    """Resolve exact source IDs against current SQL rows, using a read-only DB.

    Deleted/ambiguous rows, missing files and unreadable attachments are reported
    without taking down the text search. Never fetch remote or arbitrary paths.
    """
    ids = list(dict.fromkeys(mid for mid in message_ids if isinstance(mid, str) and mid))
    max_images = max(1, min(int(max_images), 8))
    images = []
    report = {'selected_message_count': len(ids), 'unavailable_messages': 0,
              'unavailable_images': 0, 'omitted_images': 0, 'loaded_count': 0,
              'image_limit': max_images}
    result = {'images': images, 'image_recall': report, 'recalled_images': [], 'missing_files': []}
    if not ids:
        return result
    if db_path is None:
        from event_chronicle import get_global_chronicle
        db_path = get_global_chronicle().db_path
    chat_root = chat_root or _STATIC / 'chat_images'
    generated_root = generated_root or _STATIC / 'generated_images'
    uri = Path(db_path).resolve().as_uri() + '?mode=ro'
    seen = set()
    with closing(sqlite3.connect(uri, uri=True, timeout=10)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('BEGIN')
        scope = ' AND session_id=?' if session_id is not None else ''
        for mid in ids:
            rows = conn.execute(
                'SELECT message_id, session_id, timestamp, role, images, tool_calls '
                f'FROM conversation_messages WHERE message_id=?{scope} LIMIT 2',
                (mid, session_id) if session_id is not None else (mid,)).fetchall()
            if len(rows) != 1:
                report['unavailable_messages'] += 1
                continue
            row = rows[0]
            for url, kind, attachment_id, ordinal in _attachments(row):
                identity = (mid, kind, attachment_id or str(ordinal), str(url))
                if identity in seen:
                    continue
                seen.add(identity)
                if len(images) >= max_images:
                    report['omitted_images'] += 1
                    continue
                directory = chat_root if kind == 'upload' else generated_root
                prefix = '/static/chat_images/' if kind == 'upload' else '/static/generated_images/'
                try:
                    data_url, digest = _pixels(url, directory, prefix)
                except FileNotFoundError:
                    report['unavailable_images'] += 1
                    result['missing_files'].append({'message_id': mid, 'ordinal': ordinal,
                                                    'timestamp': row['timestamp']})
                    continue
                except (OSError, ValueError, SyntaxError):
                    report['unavailable_images'] += 1
                    continue
                source_key = 'recalled_image_' + hashlib.sha256(
                    json.dumps(identity, ensure_ascii=False).encode()).hexdigest()[:20]
                origin = '人类伙伴发送' if kind == 'upload' and row['role'] == 'user' else 'AI生成' if kind == 'generated' else '消息附件'
                images.append({
                    'source_key': source_key, 'image_url': data_url,
                    'label': f'历史图片｜{row["timestamp"]}｜{origin}｜原消息 {mid}｜附件{ordinal}（本轮检索取回，非新发图片；读取当前挂载版本）',
                    'message_id': mid, 'session_id': row['session_id'],
                    'timestamp': row['timestamp'], 'attachment_id': attachment_id,
                    'attachment': {'url': url, 'sha256': digest, 'message_id': mid,
                                   **({'generation_id': attachment_id} if kind == 'generated' else {}),
                                   'session_id': row['session_id'], 'historical': True,
                                   'timestamp': row['timestamp'], 'origin': origin,
                                   'filename': url.rsplit('/', 1)[-1]},
                })
    report['loaded_count'] = len(images)
    # Keep provenance even if the subsequent vision turn fails; never persist pixels.
    result['recalled_images'] = [
        {'source': item['source_key'], 'label': item['label'], 'attachment': item['attachment']}
        for item in images]
    return result


def image_recall_note(report):
    parts = []
    if report['loaded_count']:
        parts.append(f"已从原消息读取并解码{report['loaded_count']}张历史图片，原图附在本轮视觉材料中，尚待识图。")
    if report['unavailable_images'] or report['unavailable_messages']:
        parts.append(f"{report['unavailable_messages']}条来源消息不可读取，{report['unavailable_images']}张图片文件缺失或不可读取。")
    if report['omitted_images']:
        parts.append(f"本轮图片数量上限为{report['image_limit']}张，另有{report['omitted_images']}张未加载；可缩小问题范围继续深搜。")
    if not any(report[key] for key in ('loaded_count', 'unavailable_images', 'unavailable_messages', 'omitted_images')):
        parts.append('本次返回的来源消息没有图片附件；文字中的图片描述不代表取回了原图。'
                     if report['selected_message_count'] else '本次只返回文字，没有可加载图片的原消息来源。')
    return '\n'.join(parts)


async def attach_source_images(result, message_ids):
    """One bounded attachment read after all selected text lanes are combined."""
    from .execution_context import has_request_visual_transport
    if not has_request_visual_transport():
        return result
    import asyncio
    import logging
    extra = dict(result.extra_data or {})
    try:
        attachments = await asyncio.to_thread(load_source_images, message_ids)
        attachments.pop('missing_files', None)
        extra.update(attachments)
        note = image_recall_note(attachments['image_recall'])
    except Exception as exc:
        logging.getLogger(__name__).warning('Historical attachment read failed (%s)', type(exc).__name__)
        extra['image_recall'] = {'status': 'unavailable'}
        note = '本次未能读取来源消息的附件，文字检索结果仍可使用。'
    if note:
        result.content += '\n\n[历史图片取回]\n' + note
    result.extra_data = extra
    return result
