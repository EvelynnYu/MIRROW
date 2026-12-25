"""Request-local audio copies for configured Gemini main brains; no history blobs."""
from __future__ import annotations

import base64
import copy
import io
import json
import logging
from pathlib import Path
import re
import subprocess
import threading
import wave
from contextvars import ContextVar
from datetime import datetime
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)
VOICE_ROOT = Path(__file__).parent / 'output' / 'user'
LOG_PATH = Path(__file__).resolve().parents[1] / 'logs' / 'audio_input.jsonl'
_LOG_LOCK = threading.Lock()
MAX_BYTES = 20_000_000
AUDIO_TYPES = {'input_audio', 'audio', 'audio_url', 'input_audio_url'}
NATIVE_NOTE = '【语音来源】以下录音由人类伙伴发送；同条文字是自动转写，可能存在识别误差。'
PENDING_NOTE = '【语音来源】以下录音由人类伙伴发送，自动转写尚在后台处理。'
FALLBACK_NOTE = '【语音来源】本次仅提供录音的自动转写，原始声音未进入本次模型输入。'
transcription_scope = ContextVar('native_audio_transcription', default='')


async def transcript_fallback(user_input, history):
    """Wait for local text only if a provider actually needs a text fallback."""
    job_id = transcription_scope.get()
    if job_id:
        from .transcription_jobs import result
        record = await result(job_id)
        if not record['text']:
            raise ValueError('原音频未被线路接收，且自动转写未成功，请重试')
        def fill(value):
            if isinstance(value, list):
                return [fill(v) for v in value]
            if isinstance(value, dict):
                return {k: fill(v) for k, v in value.items()}
            if isinstance(value, str):
                return value.replace(PENDING_NOTE, FALLBACK_NOTE + '\n自动转写：' + record['text'])
            return value
        user_input, history = fill(user_input), fill(history)
    return without_audio(user_input), without_audio(history)

def model_accepts_audio(model, base_url):
    # Main-chat Gemini profiles use native audio transport when selected.
    return bool(urlsplit(base_url).hostname and re.fullmatch(
        r'(?:google/)?gemini-(?:4-(?:argon|carbon|hydrogen|neon|oxygen)(?:-(?:high(?:-ci)?|thinking))?|(?:4-)?helium(?:-(?:high(?:-ci)?|thinking))?|3\.8-flash(?:-high)?)',
        str(model)))

def record_mode(*, profile_id='', message_id='', mode='', reason=''):
    """Separate from conversation/memory and paid request counters; never log bodies."""
    if not message_id:
        from behavior_scheduler.execution_context import get_request_identity
        message_id = get_request_identity()[1]
    row = {'at': datetime.now().astimezone().isoformat(), 'profile_id': str(profile_id)[:200],
           'message_id': str(message_id)[:200], 'mode': mode, 'reason': reason}
    try:
        with _LOG_LOCK:
            LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with LOG_PATH.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(row, ensure_ascii=False) + '\n')
    except OSError:
        logger.warning('Audio input diagnostics unavailable')


def has_audio(value):
    if isinstance(value, dict):
        return value.get('type') in AUDIO_TYPES or any(has_audio(v) for v in value.values())
    return isinstance(value, list) and any(has_audio(v) for v in value)


def without_audio(value):
    if isinstance(value, list):
        return [without_audio(v) for v in value if not (isinstance(v, dict) and v.get('type') in AUDIO_TYPES)]
    if isinstance(value, dict):
        return {k: without_audio(v) for k, v in value.items()}
    if isinstance(value, str):
        return value.replace(NATIVE_NOTE, FALLBACK_NOTE).replace(PENDING_NOTE, FALLBACK_NOTE)
    return value


def unsupported_audio(exc):
    """Only explicit protocol rejection permits a same-model transcript retry."""
    if getattr(exc, 'status_code', None) not in {400, 415, 422}:
        return False
    body = getattr(exc, 'body', None)
    error = body.get('error', body) if isinstance(body, dict) else {}
    message = str(error.get('message', '')).lower() if isinstance(error, dict) else ''
    explicit_input = any(term in message for term in ('input_audio', 'audio input', 'audio format', 'audio is not supported', 'support audio', '不支持音频'))
    return explicit_input and any(term in message for term in ('not support', 'unsupported', 'unknown type', 'invalid content type', '不支持'))


def _wav_copy(path):
    if path.stat().st_size > MAX_BYTES:
        raise ValueError('audio_too_large')
    raw = path.read_bytes()
    try:
        with wave.open(io.BytesIO(raw), 'rb') as wav:
            if wav.getnframes() > 0 and wav.getcomptype() == 'NONE' and wav.getsampwidth() == 2 and wav.readframes(1):
                return raw
    except (wave.Error, EOFError):
        pass
    # Recorder containers may be WebM/OGG despite an old .wav storage suffix.
    # A transmission copy normalizes the actual codec without replacing the original.
    proc = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-vn', '-ac', '1',
                           '-ar', '24000', '-c:a', 'pcm_s16le', '-fs', str(MAX_BYTES + 1), '-f', 'wav', 'pipe:1'],
                          capture_output=True, timeout=20, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if proc.returncode or not proc.stdout or len(proc.stdout) > MAX_BYTES:
        raise ValueError('audio_decode_failed')
    with wave.open(io.BytesIO(proc.stdout), 'rb') as wav:
        if wav.getnframes() == 0:
            raise ValueError('audio_empty')
    return proc.stdout


def prepare_voice_turn(attachment, prosody, profile_id, message_id='', *, root=None):
    """Return an ephemeral plan and copied attachment; no base64 enters attachment."""
    if not attachment:
        return None, attachment, prosody or {}
    from main_model_profiles import get_main_model_profiles
    from api_sources.availability import readiness
    from api_sources.trusted_media import (
        get_trusted_media_policy,
        is_profile_trusted_for,
        resolve_trusted_chain,
    )

    profiles = get_main_model_profiles()
    profile = profiles.get(profile_id)
    policy = get_trusted_media_policy()
    reason = 'audio_route_unverified'
    parts = []
    trusted_audio = False
    allow_audio = False

    if policy.audio_enabled:
        if profile and is_profile_trusted_for(profile_id, 'audio', profiles=profiles):
            allow_audio = True
        else:
            trusted_candidates = resolve_trusted_chain('audio', profiles=profiles)
            if any(readiness(src, terminal=True)['eligible'] for src in trusted_candidates):
                allow_audio = True
                trusted_audio = True
            elif policy.audio_fallback == 'fallback_current' and profile and profile.available and profile.supports_audio:
                allow_audio = True
            elif policy.audio_fallback == 'block':
                reason = 'trusted_audio_unavailable'
    elif profile and profile.available and profile.supports_audio:
        allow_audio = True

    if allow_audio:
        try:
            url = str(attachment.get('path') or '')
            match = re.fullmatch(r'/voice/user/([A-Za-z0-9_-]+\.wav)', url)
            if not match:
                raise ValueError('audio_invalid_path')
            directory = (root or VOICE_ROOT).resolve()
            path = (directory / match.group(1)).resolve()
            if not path.is_relative_to(directory):
                raise ValueError('audio_invalid_path')
            raw = _wav_copy(path)
            parts = [{'type': 'input_audio', 'input_audio': {
                'data': base64.b64encode(raw).decode('ascii'), 'format': 'wav'}}]
            reason = ''
        except (OSError, ValueError, wave.Error, EOFError, subprocess.SubprocessError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) and str(exc).startswith('audio_') else 'audio_unreadable'
    mode = 'native_trusted' if (parts and trusted_audio) else ('native' if parts else 'transcript')
    saved = copy.deepcopy(attachment)
    saved['input_preparation'] = mode
    saved['input_reason'] = reason
    record_mode(profile_id=profile_id, message_id=message_id, mode='prepared_' + ('native' if parts else 'transcript'), reason=reason)
    if parts:
        from .voice_cochlea import set_current_prosody
        set_current_prosody(None)
    return {
        'parts': parts,
        'note': NATIVE_NOTE if parts else FALLBACK_NOTE,
        'trusted_audio': bool(parts and trusted_audio),
    }, saved, {} if parts else prosody or {}


def attach_audio(user_input, plan):
    if not plan:
        return user_input
    content = copy.deepcopy(user_input) if isinstance(user_input, list) else [{'type': 'text', 'text': user_input or ''}]
    return [*content, {'type': 'text', 'text': plan['note']}, *copy.deepcopy(plan['parts'])]
