"""ElevenLabs 语音链路隔离测试：切段、错误映射、引擎调度与缓存隔离。"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from voice_manager import elevenlabs_tts as e
from voice_manager import tts_pipeline


def test_clean_for_speech_keeps_audio_tags_strips_markup():
    raw = (
        "**Hello** [sighs] `rm -rf` https://example.com [breath]\n"
        "- [whispers] come here\n"
        "```python\nprint('x')\n```"
    )
    cleaned = e.clean_for_speech(raw)
    assert "[sighs]" in cleaned and "[breath]" in cleaned and "[whispers]" in cleaned
    assert "**" not in cleaned
    assert "https://" not in cleaned
    assert "print(" not in cleaned
    assert "- " not in cleaned.splitlines()[1]


@pytest.mark.asyncio
async def test_synthesize_cleans_before_request(monkeypatch):
    seen = []

    async def fake_request(chunk, fmt):
        seen.append(chunk)
        return b"\xff" * 200

    monkeypatch.setattr(e, "_request", fake_request)
    await e.synthesize("**Hey** [sighs] there https://x.y/z")
    assert seen == ["Hey [sighs] there"]


def test_split_text_short_passthrough():
    assert e.split_text("Hello there.") == ["Hello there."]
    assert e.split_text("   ") == []


def test_split_text_respects_limit():
    text = " ".join(["A short sentence for testing chunk boundaries."] * 100)
    chunks = e.split_text(text)
    assert len(chunks) > 1
    assert max(len(c) for c in chunks) <= e._CHUNK_LIMIT


def test_split_text_hardcuts_oversized_sentence():
    chunks = e.split_text("x" * (e._CHUNK_LIMIT * 2 + 10))
    assert len(chunks) == 3
    assert max(len(c) for c in chunks) <= e._CHUNK_LIMIT


@pytest.mark.asyncio
async def test_synthesize_single_chunk_returns_mp3(monkeypatch):
    calls = []

    async def fake_request(chunk, fmt):
        calls.append((chunk, fmt))
        return b"\xff" * 200

    monkeypatch.setattr(e, "_request", fake_request)
    audio, ext = await e.synthesize("Hello.")
    assert ext == "mp3"
    assert audio == b"\xff" * 200
    assert calls == [("Hello.", "mp3_44100_128")]


@pytest.mark.asyncio
async def test_synthesize_long_text_chunks_mp3_and_concats_wav(monkeypatch):
    import numpy as np

    calls = []

    async def fake_request(chunk, fmt):
        calls.append((fmt, len(chunk)))
        return b"\xff" * 200

    monkeypatch.setattr(e, "_request", fake_request)
    monkeypatch.setattr(e, "_decode_mp3", lambda data: (np.zeros(100, dtype="float32"), 44100))
    text = " ".join(["Sentence number one for long text."] * 300)
    audio, ext = await e.synthesize(text)
    assert ext == "wav"
    assert audio[:4] == b"RIFF"
    assert len(calls) > 1
    # 免费档只开放 mp3 输出，拼接在本地解码后完成
    assert all(fmt == "mp3_44100_128" for fmt, _ in calls)


def test_describe_error_maps_status_without_key():
    unauthorized = SimpleNamespace(status_code=401, json=lambda: {"detail": "bad"}, text="")
    assert "401" in e._describe_error(unauthorized)
    limited = SimpleNamespace(status_code=429, json=lambda: {"detail": "x"}, text="")
    assert "429" in e._describe_error(limited)
    broken = SimpleNamespace(status_code=500, json=lambda: {"detail": "boom"}, text="")
    assert "boom" in e._describe_error(broken)


def test_describe_error_detects_exhausted_quota():
    quota = SimpleNamespace(
        status_code=401,
        json=lambda: {"detail": {"status": "quota_exceeded", "message": "0 credits remaining"}},
        text="",
    )
    assert "额度已用完" in e._describe_error(quota)


def test_missing_configuration_raises(monkeypatch):
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    with pytest.raises(e.ElevenLabsError):
        e._api_key()
    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-key")
    monkeypatch.delenv("ELEVENLABS_VOICE_ID", raising=False)
    with pytest.raises(e.ElevenLabsError):
        e.voice_id()


def test_provider_dispatch_and_cache_tag(monkeypatch):
    monkeypatch.setenv("MIRROW_TTS_PROVIDER", "elevenlabs")
    monkeypatch.setenv("ELEVENLABS_VOICE_ID", "voice-a")
    monkeypatch.setenv("ELEVENLABS_MODEL_ID", "eleven_v4")
    assert tts_pipeline.tts_provider() == "elevenlabs"
    assert tts_pipeline.cache_tag() == "elevenlabs:voice-a:eleven_v4"

    monkeypatch.setenv("MIRROW_TTS_PROVIDER", "rvc")
    assert tts_pipeline.cache_tag() == "rvc:k_male_v2"


@pytest.mark.asyncio
async def test_route_cache_is_namespaced_by_engine(monkeypatch, tmp_path):
    from routers import voice_router

    monkeypatch.setattr(voice_router, "_TTS_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(tts_pipeline, "text_to_k_voice_sync", lambda text, pitch: (b"AUDIO" * 50, "mp3"))

    seen = []

    def fake_cache_tag():
        tag = "elevenlabs:voice-a:eleven_v4" if not seen else "rvc:k_male_v2"
        return tag

    monkeypatch.setattr(tts_pipeline, "cache_tag", fake_cache_tag)
    first = await voice_router.voice_tts_rest({"text": "Hi.", "content_hash": "same-hash"})
    seen.append(1)
    second = await voice_router.voice_tts_rest({"text": "Hi.", "content_hash": "same-hash"})
    assert first["voice_path"] != second["voice_path"]
    assert second.get("cached") is False

    # 同一引擎重复请求命中缓存，不重复合成
    third = await voice_router.voice_tts_rest({"text": "Hi.", "content_hash": "same-hash"})
    assert third.get("cached") is True
    assert third["voice_path"] == second["voice_path"]


def test_clean_for_speech_normalizes_fullwidth_english_tags():
    raw = "［breathy］ Hello 【soft chuckle】 【测试中文保留】 【生成模型：test】"
    cleaned = e.clean_for_speech(raw)
    assert "[breathy]" in cleaned
    assert "[soft chuckle]" in cleaned
    assert "【测试中文保留】" in cleaned
    assert "生成模型" not in cleaned


@pytest.mark.asyncio
async def test_request_omits_voice_settings_for_expressive_models(monkeypatch):
    sent_payloads = []

    class FakeResponse:
        status_code = 200
        content = b"\xff" * 200
        text = ""

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, params=None, json=None, headers=None):
            sent_payloads.append(json)
            return FakeResponse()

    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-key")
    monkeypatch.setenv("ELEVENLABS_VOICE_ID", "voice-a")
    monkeypatch.setattr(e.httpx, "AsyncClient", FakeClient)

    monkeypatch.setenv("ELEVENLABS_MODEL_ID", "eleven_v4")
    await e._request("[breathy] Hi.", "mp3_44100_128")
    assert "voice_settings" not in sent_payloads[-1]

    monkeypatch.setenv("ELEVENLABS_MODEL_ID", "eleven_v3")
    await e._request("[sighs] Hi.", "mp3_44100_128")
    assert "voice_settings" not in sent_payloads[-1]

    monkeypatch.setenv("ELEVENLABS_MODEL_ID", "eleven_multilingual_v2")
    await e._request("Hi.", "mp3_44100_128")
    assert sent_payloads[-1]["voice_settings"] == e._DEFAULT_VOICE_SETTINGS


def test_send_voice_pro_guide_supports_freeform_brackets():
    from behavior_scheduler.voice_tool import SendVoiceTool

    guide = SendVoiceTool.pro_guide
    assert "[]" in guide
    assert "300" in guide
    assert "[breathy]" in guide and "[chuckles]" in guide
