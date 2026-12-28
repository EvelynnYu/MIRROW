import asyncio
import copy
import io
import json
import sqlite3
import sys
import threading
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

_BACKEND = str(Path(__file__).resolve().parents[1])
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from voice_manager import transcription_jobs as jobs
from voice_manager import native_input as audio


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, 'ROOT', tmp_path / 'jobs')
    monkeypatch.setattr(jobs, '_workers', {})
    monkeypatch.setattr(jobs, '_publishers', {})
    monkeypatch.setattr(audio, 'VOICE_ROOT', tmp_path / 'audio')
    monkeypatch.setattr(audio, 'LOG_PATH', tmp_path / 'audit.jsonl')
    import main_model_profiles
    monkeypatch.setattr(main_model_profiles, 'get_main_model_profiles', lambda: {
        'native': SimpleNamespace(available=True, supports_audio=True),
        'text': SimpleNamespace(available=True, supports_audio=False)})
    return tmp_path


def wav():
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as stream:
        stream.setnchannels(1); stream.setsampwidth(2); stream.setframerate(16000)
        stream.writeframes(b'\x00\x01' * 1600)
    return buf.getvalue()


def test_synthetic_recording_retains_pause_pitch_energy_and_rising_tail():
    import numpy as np
    from voice_manager.auditory_cortex import analyze_prosody

    rate = 16000
    t = np.arange(3 * rate) / rate
    frequency = 120 + 160 * np.clip((t - 2.2) / .8, 0, 1)
    samples = .8 * np.sin(2 * np.pi * np.cumsum(frequency) / rate)
    samples[int(.6 * rate):int(1.4 * rate)] = 0

    def analyze(signal):
        buf = io.BytesIO()
        with wave.open(buf, 'wb') as writer:
            writer.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
            writer.writeframes((signal * 32767).astype('<i2').tobytes())
        return analyze_prosody(buf.getvalue())

    result = analyze(samples)
    assert result['duration_sec'] == pytest.approx(3)
    assert 110 < result['pitch_mean_hz'] < 180
    assert -20 < result['energy_db'] < 0
    assert result['tail_trend'] == 'rising' and result['pause_count'] == 1
    assert result['summary'] and result['speech_rate'] > 0
    fast_signal = .3 * np.sin(2 * np.pi * 400 * t * (1 + .5 * np.sin(2 * np.pi * 8 * t)))
    assert analyze(fast_signal)['speech_rate'] > 3
    assert analyze(samples[:1600])['duration_sec'] == pytest.approx(.1)
    silence = analyze(np.zeros(rate))
    assert silence['pitch_mean_hz'] == 0 and silence['energy_db'] < -90


@pytest.mark.asyncio
async def test_send_and_native_prepare_finish_before_slow_stt(isolated, monkeypatch):
    import voice_manager.stt_engine as stt
    entered, release = threading.Event(), threading.Event()
    def transcribe(raw):
        entered.set(); assert release.wait(5); return '合成转写'
    monkeypatch.setattr(stt, 'transcribe', transcribe)
    upload = await jobs.stage(wav(), 1)
    attachment = {'path': upload['voice_path'], 'text': '', 'transcription_id': upload['transcription_id'], 'transcription_status': 'pending'}
    try:
        plan, saved, _ = await asyncio.wait_for(jobs.prepare(attachment, {}, 'native'), 2)
        assert plan['parts'] and plan['note'] == audio.PENDING_NOTE
        assert saved['text'] == '' and entered.is_set() and not release.is_set()
        assert not audio.has_audio(saved)
        fallback = asyncio.create_task(jobs.prepare(attachment, {}, 'text'))
        await asyncio.sleep(.03)
        assert not fallback.done()
    finally:
        release.set()
    _, text_saved, _ = await fallback
    assert text_saved['text'] == '合成转写'
    assert attachment['text'] == ''


@pytest.mark.asyncio
async def test_provider_fallback_gets_text_without_waiting_for_publication(isolated, monkeypatch):
    monkeypatch.setattr(jobs, 'result', AsyncMock(return_value={'text': '真实转写'}))
    token = audio.transcription_scope.set('synthetic')
    before = [{'role': 'system', 'content': 'stable'}, {'role': 'user', 'content': audio.attach_audio('🔈 语音消息', {
        'parts': [{'type': 'input_audio', 'input_audio': {'data': 'opaque', 'format': 'wav'}}], 'note': audio.PENDING_NOTE})}]
    original = copy.deepcopy(before)
    try:
        _, history = await audio.transcript_fallback('', before)
    finally:
        audio.transcription_scope.reset(token)
    assert not audio.has_audio(history) and '真实转写' in str(history)
    assert history[0] == before[0] and before == original


@pytest.mark.asyncio
async def test_no_fabricated_fallback_when_transcript_empty(isolated, monkeypatch):
    monkeypatch.setattr(jobs, 'result', AsyncMock(return_value={'text': ''}))
    token = audio.transcription_scope.set('synthetic')
    try:
        with pytest.raises(ValueError, match='转写未成功'):
            await audio.transcript_fallback('', [])
    finally:
        audio.transcription_scope.reset(token)


@pytest.fixture
def chronicle(isolated):
    from event_chronicle import EventChronicleDB
    # Minimal isolated real SQLite, never instantiate the production singleton.
    obj = EventChronicleDB.__new__(EventChronicleDB)
    obj.db_path = str(isolated / 'messages.sqlite')
    obj._lock = threading.RLock()
    with sqlite3.connect(obj.db_path) as conn:
        conn.execute('CREATE TABLE conversation_messages (session_id TEXT,message_id TEXT,role TEXT,content TEXT,voice_attachment TEXT,timestamp TEXT,images TEXT)')
    return obj


def insert_voice(chronicle, job_id='a'*32):
    attachment = {'path': f'/voice/user/{job_id}.wav', 'text': '', 'transcription_id': job_id, 'transcription_status': 'pending'}
    with sqlite3.connect(chronicle.db_path) as conn:
        conn.execute('INSERT INTO conversation_messages VALUES (?,?,?,?,?,?,?)',
                     ('s', 'm', 'user', '🔈 语音消息', json.dumps(attachment), '2026-11-08T12:00:00', 'keep-images'))
    return attachment


def test_sql_patch_is_idempotent_preserves_timestamp_and_other_fields(chronicle):
    insert_voice(chronicle)
    first = chronicle.complete_voice_transcription('s', 'm', 'a'*32, '🔈 语音消息', '原话', 'ready')
    second = chronicle.complete_voice_transcription('s', 'm', 'a'*32, '🔈 语音消息', '原话', 'ready')
    assert first == second
    assert first['timestamp'] == '2026-11-08T12:00:00' and first['images'] == 'keep-images'
    assert first['content'] == json.loads(first['voice_attachment'])['text'] == '原话'


def test_pending_resend_manual_text_stays_authoritative(chronicle):
    insert_voice(chronicle)
    with sqlite3.connect(chronicle.db_path) as conn:
        conn.execute("UPDATE conversation_messages SET content='我的手工纠错'")
    for _ in range(2):
        row = chronicle.complete_voice_transcription('s', 'm', 'a'*32, '我的手工纠错', '识别错字', 'ready')
        assert row['content'] == '我的手工纠错'
        assert json.loads(row['voice_attachment'])['text'] == '识别错字'


@pytest.mark.asyncio
async def test_ready_transcript_reused_on_native_resend(isolated):
    job_id = 'c'*32
    audio.VOICE_ROOT.mkdir(parents=True)
    (audio.VOICE_ROOT / f'{job_id}.wav').write_bytes(wav())
    jobs._save({'id': job_id, 'status': 'ready', 'text': '已完成文字'})
    plan, saved, _ = await jobs.prepare({'path': f'/voice/user/{job_id}.wav', 'text': '',
                                       'transcription_id': job_id, 'transcription_status': 'pending'}, {}, 'native')
    assert plan['parts'] and saved['text'] == '已完成文字' and saved['transcription_status'] == 'ready'


@pytest.mark.asyncio
async def test_binding_only_transfers_after_original_row_deleted(isolated, monkeypatch):
    import event_chronicle
    job_id = 'd'*32
    attachment = {'path': f'/voice/user/{job_id}.wav', 'transcription_id': job_id}
    jobs._save({'id': job_id, 'status': 'pending', 'text': '', 'applied': True,
                'binding': {'session_id': 's', 'message_id': 'old', 'content': '🔈 语音消息'}})
    rows = {'old': {'message_id': 'old'}, 'new': {'session_id': 's', 'role': 'user', 'voice_attachment': json.dumps(attachment)}}
    monkeypatch.setattr(event_chronicle, 'get_global_chronicle', lambda: SimpleNamespace(get_message_by_msg_id=lambda mid: rows.get(mid)))
    monkeypatch.setattr(jobs, '_spawn', lambda *_: None)
    jobs.bind(attachment, 's', 'new', '手工修正')
    assert jobs.read(job_id)['binding']['message_id'] == 'old'
    del rows['old']
    jobs.bind(attachment, 's', 'new', '手工修正')
    assert jobs.read(job_id)['binding']['message_id'] == 'new'
    assert not jobs.read(job_id)['applied']


@pytest.mark.parametrize('mutation', ['edit', 'delete', 'replace_attachment', 'wrong_session'])
def test_late_transcript_does_not_overwrite_or_resurrect(chronicle, mutation):
    insert_voice(chronicle)
    with sqlite3.connect(chronicle.db_path) as conn:
        if mutation == 'edit': conn.execute("UPDATE conversation_messages SET content='手工修正'")
        if mutation == 'delete': conn.execute('DELETE FROM conversation_messages')
        if mutation == 'replace_attachment': conn.execute("UPDATE conversation_messages SET voice_attachment='{}'")
        before = conn.execute('SELECT * FROM conversation_messages').fetchall()
    assert chronicle.complete_voice_transcription('other' if mutation == 'wrong_session' else 's', 'm', 'a'*32, '🔈 语音消息', '迟到文字', 'ready') is None
    with sqlite3.connect(chronicle.db_path) as conn:
        assert conn.execute('SELECT * FROM conversation_messages').fetchall() == before


@pytest.mark.asyncio
async def test_publication_waits_for_generation_and_retains_restart_binding(isolated, monkeypatch):
    import chat_turn_guard
    import voice_manager.transcription_storage as storage
    job_id = 'a'*32
    jobs._save({'id': job_id, 'text': '原话', 'status': 'ready', 'applied': False,
                'binding': {'session_id': 'synthetic-session', 'message_id': 'm', 'content': '🔈 语音消息'}})
    guard = SimpleNamespace(status=lambda *_: state[0])
    state = ['running']
    monkeypatch.setattr(chat_turn_guard, 'get_chat_turn_guard', lambda: guard)
    apply = AsyncMock(return_value=True); monkeypatch.setattr(storage, 'apply_result', apply)
    notify = AsyncMock(); monkeypatch.setattr(jobs, '_notify', notify)
    task = asyncio.create_task(jobs._publish(job_id))
    await asyncio.sleep(.03)
    apply.assert_not_awaited()
    state[0] = 'completed'
    await asyncio.wait_for(task, 2)
    apply.assert_awaited_once(); notify.assert_awaited_once()
    assert jobs.read(job_id)['applied']


@pytest.mark.asyncio
async def test_failed_publication_keeps_durable_retry(isolated, monkeypatch):
    import voice_manager.transcription_storage as storage
    job_id = 'b'*32
    jobs._save({'id': job_id, 'text': '原话', 'status': 'ready', 'applied': False,
                'binding': {'session_id': 'synthetic-session', 'message_id': 'm', 'content': '🔈 语音消息'}})
    monkeypatch.setattr(storage, 'apply_result', AsyncMock(side_effect=OSError('synthetic disk error')))
    await jobs._publish(job_id)
    assert jobs.read(job_id)['applied'] is False
    success = AsyncMock(return_value=False); monkeypatch.setattr(storage, 'apply_result', success)
    jobs.resume()
    await asyncio.gather(*jobs._publishers.values())
    assert jobs.read(job_id)['applied']
