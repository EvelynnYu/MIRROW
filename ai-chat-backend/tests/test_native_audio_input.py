import ast
import base64
import copy
import io
import json
import sys
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import openai
import pytest

_BACKEND = str(Path(__file__).resolve().parents[1])
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from voice_manager import native_input as audio


def wav_bytes():
    out = io.BytesIO()
    with wave.open(out, 'wb') as stream:
        stream.setnchannels(1); stream.setsampwidth(2); stream.setframerate(16000)
        stream.writeframes(b'\x01\x00' * 1600)
    return out.getvalue()


@pytest.fixture
def setup_voice(tmp_path, monkeypatch):
    import main_model_profiles
    monkeypatch.setattr(audio, 'LOG_PATH', tmp_path / 'audit.jsonl')
    monkeypatch.setattr(main_model_profiles, 'get_main_model_profiles', lambda: {
        'verified': SimpleNamespace(available=True, supports_audio=True),
        'unverified': SimpleNamespace(available=True, supports_audio=False)})
    raw = wav_bytes()
    (tmp_path / 'synthetic.wav').write_bytes(raw)
    return tmp_path, raw


def test_original_attachment_preserved_native_clears_prosody(setup_voice):
    root, raw = setup_voice
    from voice_manager.voice_cochlea import set_current_prosody, peek_prosody
    set_current_prosody({'summary': 'old classification'})
    attachment = {'path': '/voice/user/synthetic.wav', 'text': '原始转写', 'tone': '预分类'}
    before = copy.deepcopy(attachment)
    plan, saved, prosody = audio.prepare_voice_turn(attachment, {'summary': '预分类'}, 'verified', root=root)
    assert audio.has_audio(plan['parts']) and not prosody and peek_prosody() is None
    assert saved['input_preparation'] == 'native' and saved['tone'] == '预分类'
    assert attachment == before and (root / 'synthetic.wav').read_bytes() == raw
    assert base64.b64decode(plan['parts'][0]['input_audio']['data']) == raw
    assert not audio.has_audio(saved)
    assert '原始转写' not in (root / 'audit.jsonl').read_text(encoding='utf-8')


@pytest.mark.parametrize('path', ['/voice/user/../outside.wav', 'https://example.invalid/a.wav', 'C:/a.wav', '/voice/user/missing.wav'])
def test_invalid_or_missing_file_transcript_only(setup_voice, path):
    root, _ = setup_voice
    plan, saved, _ = audio.prepare_voice_turn({'path': path}, {}, 'verified', root=root)
    assert not audio.has_audio(plan) and saved['input_preparation'] == 'transcript' and saved['input_reason']


def test_unverified_route_never_reads_file(setup_voice, monkeypatch):
    root, _ = setup_voice
    monkeypatch.setattr(audio, '_wav_copy', lambda _: pytest.fail('unverified audio read'))
    plan, saved, prosody = audio.prepare_voice_turn({'path': '/voice/user/synthetic.wav'}, {'summary': 'legacy'}, 'unverified', root=root)
    assert saved['input_reason'] == 'audio_route_unverified' and prosody['summary'] == 'legacy'
    assert plan['note'] == audio.FALLBACK_NOTE


def test_audio_redaction_measurement_and_history_copy():
    from context_inspection import redact
    from prompt_ledger import _text_measure
    part = {'type': 'input_audio', 'input_audio': {'data': 'SENSITIVE_AUDIO_BYTES', 'format': 'wav'}}
    messages = [{'role': 'system', 'content': 'fixed identity'}, {'role': 'user', 'content': audio.attach_audio('caption', {'parts': [part], 'note': audio.NATIVE_NOTE})}]
    original = copy.deepcopy(messages)
    from context_builder.channel_projection import prepare
    projected, _ = prepare(messages)
    assert audio.has_audio(projected) and messages == original
    assert sum(m['role'] == 'system' for m in projected) == 1
    assert 'SENSITIVE' not in repr(redact(projected))
    assert _text_measure(part) == (7, '[audio]')
    clean = audio.without_audio(projected)
    assert not audio.has_audio(clean) and audio.FALLBACK_NOTE in repr(clean)
    assert clean[0] == projected[0] and audio.has_audio(projected)


def test_http_and_ws_wire_plan_into_shared_scheduler():
    tree = ast.parse((Path(__file__).resolve().parents[1] / 'main.py').read_text(encoding='utf-8'))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == 'process_message' and isinstance(n.func.value, ast.Name) and n.func.value.id == 'behavior_scheduler']
    assert len(calls) == 2
    assert all(any(k.arg == 'audio_input' for k in c.keywords) for c in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['none', 'unsupported', 'rate_limit', 'refusal'])
async def test_real_wrapper_preserves_audio_or_same_model_fallback(monkeypatch, tmp_path, failure):
    from behavior_scheduler import llm_wrapper as module
    import api_sources.sdk_audit
    import context_inspection
    monkeypatch.setattr(audio, 'LOG_PATH', tmp_path / 'audit.jsonl')
    wrapper = module.OpenAICompatibleWrapper(api_key='synthetic', base_url='https://synthetic.invalid/v1', model='gemini-4-argon')
    monkeypatch.setattr(wrapper, '_get_client', lambda: SimpleNamespace(base_url=wrapper.base_url))
    monkeypatch.setattr(wrapper, '_create_system_prompt', lambda: 'stable tools')
    monkeypatch.setattr(module, 'log_token_usage', AsyncMock())
    logs = []
    monkeypatch.setattr(module, '_append_jsonl', lambda _, data: logs.append(data))
    observations = []
    monkeypatch.setattr(context_inspection, 'observe_provider', lambda messages, **_: observations.append(copy.deepcopy(messages)))
    monkeypatch.setattr(context_inspection, 'finish_provider', lambda *a, **k: None)
    reply = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='reply', refusal=None, reasoning_content=None), finish_reason='stop')], usage=None)
    responses = [reply]
    if failure in {'unsupported', 'rate_limit'}:
        error = openai.APIStatusError('SENSITIVE_AUDIO_BYTES', response=httpx.Response(400 if failure == 'unsupported' else 429, request=httpx.Request('POST', 'https://synthetic.invalid')),
            body={'error': {'message': 'input_audio not supported SENSITIVE_AUDIO_BYTES' if failure == 'unsupported' else 'limited'}})
        responses = [error, reply]
    if failure == 'refusal':
        reply.choices[0].message.refusal = 'refused'
        reply.choices[0].finish_reason = 'content_filter'
    call = AsyncMock(side_effect=responses)
    monkeypatch.setattr(api_sources.sdk_audit, 'call_sdk', call)
    user = audio.attach_audio('transcription', {'note': audio.NATIVE_NOTE, 'parts': [{'type': 'input_audio', 'input_audio': {'data': 'SENSITIVE_AUDIO_BYTES', 'format': 'wav'}}]})
    history = [{'role': 'user', 'content': 'old sentence'}, {'role': 'assistant', 'content': 'old reply'}]
    result = await wrapper.execute(user_input=user, conversation_history=history, system_prompt='fixed identity')
    assert audio.has_audio(observations[0])
    assert 'SENSITIVE_AUDIO_BYTES' not in repr(logs)
    if failure == 'unsupported':
        assert call.await_count == 2 and result['audio_degraded'] and not audio.has_audio(observations[1])
        assert observations[0][:-1] == observations[1][:-1]
        assert {c.args[1]['model'] for c in call.await_args_list} == {wrapper.model}
    elif failure == 'rate_limit':
        assert call.await_count == 1 and 'SENSITIVE' not in result['error']
    else:
        assert call.await_count == 1 and audio.has_audio(result['request_user_content'])
        assert bool(result['refusal']) == (failure == 'refusal')


def test_audio_policy_covers_enabled_gemini_routes_only():
    for model in ['gemini-4-argon', 'gemini-4-argon-high', 'gemini-4-carbon',
                  'gemini-4-hydrogen', 'gemini-3.8-flash-high', 'gemini-3.8-flash']:
        assert audio.model_accepts_audio(model, 'https://synthetic.invalid/v1')
    for model in ['deepseek-v4-pro', 'glm-5.3-flash', 'not-gemini-4-argon']:
        assert not audio.model_accepts_audio(model, 'https://synthetic.invalid/v1')


def test_content_refusal_is_not_protocol_rejection():
    exc = SimpleNamespace(status_code=400, body={'error': {'message': 'Audio containing this content is not allowed'}})
    assert not audio.unsupported_audio(exc)


def test_degradation_receipt_has_turn_identity(tmp_path, monkeypatch):
    from behavior_scheduler.execution_context import set_request_identity, reset_request_identity
    monkeypatch.setattr(audio, 'LOG_PATH', tmp_path / 'audit.jsonl')
    tokens = set_request_identity('session', 'original-voice-id', 'turn')
    try:
        audio.record_mode(profile_id='synthetic', mode='transcript', reason='audio_input_unsupported')
    finally:
        reset_request_identity(tokens)
    assert json.loads((tmp_path / 'audit.jsonl').read_text(encoding='utf-8'))['message_id'] == 'original-voice-id'
