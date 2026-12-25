"""Local STT independent of native-audio generation; durable results, same message."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, HTTPException

ROOT = Path(__file__).resolve().parents[1] / 'data' / 'voice_transcription'
_workers: dict[str, asyncio.Task] = {}
_publishers: dict[str, asyncio.Task] = {}
_notify = None
logger = logging.getLogger(__name__)
router = APIRouter(prefix='/api/voice', tags=['voice'])


def _path(job_id):
    if not re.fullmatch(r'[a-f0-9]{32}', str(job_id)):
        raise ValueError('invalid_transcription_id')
    return ROOT / f'{job_id}.json'


def read(job_id):
    return json.loads(_path(job_id).read_text(encoding='utf-8'))


def _save(record):
    path = _path(record['id'])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(record, ensure_ascii=False), encoding='utf-8')
    tmp.replace(path)


def _spawn(table, job_id, work):
    if job_id in table and not table[job_id].done():
        return table[job_id]
    task = asyncio.create_task(work(job_id))
    table[job_id] = task
    task.add_done_callback(lambda done: table.pop(job_id, None) if table.get(job_id) is done else None)
    return task


async def _transcribe(job_id):
    record = read(job_id)
    if record['status'] != 'pending':
        return record
    try:
        from .native_input import VOICE_ROOT
        from .stt_engine import transcribe
        text = await asyncio.to_thread(transcribe, (VOICE_ROOT / f'{job_id}.wav').read_bytes())
        status = 'ready' if str(text or '').strip() else 'empty'
    except Exception:
        text, status = '', 'failed'
        logger.warning('Local voice transcription failed: %s', job_id)
    # A binding may have arrived while STT was running. Preserve it.
    record = read(job_id)
    record.update(text=str(text or '').strip(), status=status)
    _save(record)
    return record


async def result(job_id):
    record = read(job_id)
    if record['status'] == 'pending':
        # Cancellation of a chat request must not cancel its archival STT.
        record = await asyncio.shield(_spawn(_workers, job_id, _transcribe))
    return record


async def stage(audio_bytes, duration=0):
    from .native_input import VOICE_ROOT, MAX_BYTES
    if not audio_bytes or len(audio_bytes) > MAX_BYTES:
        raise HTTPException(413, '录音为空或超过上传大小限制')
    job_id = uuid4().hex
    VOICE_ROOT.mkdir(parents=True, exist_ok=True)
    (VOICE_ROOT / f'{job_id}.wav').write_bytes(audio_bytes)
    record = {'id': job_id, 'status': 'pending', 'text': '', 'binding': None, 'applied': False}
    _save(record)
    _spawn(_workers, job_id, _transcribe)
    return {'text': '', 'voice_path': f'/voice/user/{job_id}.wav',
            'voice_duration': duration, 'transcription_id': job_id,
            'transcription_status': 'pending', 'prosody': {}, 'cochlea': {}, 'tone_label': ''}


def attachment_job(attachment):
    job_id = (attachment or {}).get('transcription_id')
    if not job_id:
        return ''
    _path(job_id)
    if attachment.get('path') != f'/voice/user/{job_id}.wav':
        raise ValueError('transcription_attachment_mismatch')
    return job_id


async def prepare(attachment, prosody, profile_id, message_id=''):
    from .native_input import prepare_voice_turn, PENDING_NOTE
    plan, saved, prosody = await asyncio.to_thread(
        prepare_voice_turn, attachment, prosody, profile_id, message_id)
    job_id = attachment_job(saved)
    if not job_id:
        return plan, saved, prosody
    cached = read(job_id)
    if cached['status'] != 'pending':
        saved.update(text=cached['text'], transcription_status=cached['status'])
    if plan['parts']:
        plan['transcription_id'] = job_id
        if not saved.get('text'):
            plan['note'] = PENDING_NOTE
    else:
        if saved.get('input_reason') == 'trusted_audio_unavailable':
            raise ValueError('当前信任原声渠道均不可用，已按隐私策略拦截原声发送；请检查配置或改为本地转写兜底')
        # A manual route change or unreadable audio needs real text first.
        record = await result(job_id)
        if not record['text']:
            raise ValueError('语音转写未成功，当前线路不能接收原录音；请重试或切换直听线路')
        saved.update(text=record['text'], transcription_status=record['status'])
    return plan, saved, prosody


def bind(attachment, session_id, message_id, content):
    job_id = attachment_job(attachment)
    if not job_id or not session_id or not message_id:
        return
    record = read(job_id)
    binding = {'session_id': session_id, 'message_id': message_id, 'content': content}
    if record.get('binding') and record['binding'] != binding:
        # replace_turn creates a new ID after removing the old row. Transfer
        # ownership only between these accepted rows, not arbitrary uploads.
        from event_chronicle import get_global_chronicle
        chronicle = get_global_chronicle()
        old = chronicle.get_message_by_msg_id(record['binding']['message_id'])
        current = chronicle.get_message_by_msg_id(message_id) or {}
        current_voice = json.loads(current.get('voice_attachment') or '{}')
        if (old or current.get('session_id') != session_id or current.get('role') != 'user'
                or current_voice.get('transcription_id') != job_id
                or current_voice.get('path') != attachment.get('path')):
            return
        record['applied'] = False
    record['binding'] = binding
    _save(record)
    _spawn(_publishers, job_id, _publish)


async def _publish(job_id):
    try:
        await result(job_id)
        from chat_turn_guard import get_chat_turn_guard
        from shared_state import get_session_op_lock
        from .transcription_storage import apply_result
        while True:
            record = read(job_id)
            binding = record.get('binding')
            if not binding or record.get('applied'):
                return
            sid, mid = binding['session_id'], binding['message_id']
            # Do not let the final chat persistence overwrite the completed STT.
            # Provider fallback waits only for result(), never for this publisher.
            if get_chat_turn_guard().status(sid, mid) == 'running':
                await asyncio.sleep(.5)
                continue
            async with get_session_op_lock(sid):
                record = read(job_id)
                if record.get('applied'):
                    return
                if record.get('binding') != binding:
                    continue
                if get_chat_turn_guard().status(sid, mid) == 'running':
                    continue
                changed = await apply_result(record)
                record['applied'] = True
                _save(record)
            if changed and _notify:
                await _notify(sid, mid)
            return
    except Exception:
        # Keep durable binding for next startup; never recreate deleted messages.
        logger.exception('Voice transcript publication pending: %s', job_id)


async def flush_ready(session_id):
    """Before building a new turn, publish already-finished earlier voice text."""
    from chat_turn_guard import get_chat_turn_guard
    if not ROOT.exists():
        return
    for path in ROOT.glob('*.json'):
        record = read(path.stem)
        binding = record.get('binding') or {}
        if (binding.get('session_id') == session_id and not record.get('applied')
                and record['status'] != 'pending'
                and get_chat_turn_guard().status(session_id, binding['message_id']) != 'running'):
            await _publish(path.stem)


def resume(notify=None):
    global _notify
    _notify = notify
    if ROOT.exists():
        for path in ROOT.glob('*.json'):
            try:
                record = read(path.stem)
                if record.get('binding') and not record.get('applied'):
                    _spawn(_publishers, path.stem, _publish)
            except (ValueError, OSError):
                logger.warning('Invalid voice transcription journal')


@router.get('/transcription/{job_id}')
async def transcription_status(job_id: str):
    from fastapi.responses import JSONResponse
    try:
        record = read(job_id)
    except (ValueError, OSError):
        raise HTTPException(404, '转写记录不存在')
    return JSONResponse({'status': record['status'], 'text': record['text']},
                        headers={'Cache-Control': 'no-store'})
