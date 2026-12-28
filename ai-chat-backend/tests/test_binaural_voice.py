import asyncio
import io
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import numpy as np
import soundfile as sf

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from behavior_scheduler.voice_tool import SendVoiceTool
from voice_manager import binaural, tts_pipeline


def _synthetic_voice_wav(sr: int = 24000, seconds: float = 0.35) -> tuple[np.ndarray, bytes]:
    t = np.linspace(0.0, seconds, int(sr * seconds), endpoint=False, dtype=np.float32)
    wave = (
        0.35 * np.sin(2.0 * np.pi * 160.0 * t)
        + 0.18 * np.sin(2.0 * np.pi * 320.0 * t)
        + 0.10 * np.sin(2.0 * np.pi * 4200.0 * t)
    ).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, (wave * 32767.0).astype(np.int16), sr, format="WAV", subtype="PCM_16")
    return wave, buf.getvalue()


def test_normalize_ear_and_cache_tag_distinction():
    assert binaural.normalize_ear("") == ""
    assert binaural.normalize_ear("center") == ""
    assert binaural.normalize_ear("LEFT") == "left"
    assert binaural.normalize_ear("左耳") == "left"
    assert binaural.normalize_ear("right") == "right"
    assert binaural.normalize_ear("close") == "close"
    assert binaural.normalize_ear("贴耳") == "close"
    assert tts_pipeline.cache_tag() != tts_pipeline.cache_tag("left")
    assert tts_pipeline.cache_tag("left") != tts_pipeline.cache_tag("right")


def test_apply_binaural_pcm_spatial_asymmetry_and_close_balance():
    mono, _ = _synthetic_voice_wav()
    sr = 24000

    left = binaural.apply_binaural_pcm(mono, sr, "left")
    right = binaural.apply_binaural_pcm(mono, sr, "right")
    close = binaural.apply_binaural_pcm(mono, sr, "close")

    assert left.shape == (mono.shape[0], 2)
    rms_l_near = float(np.sqrt(np.mean(left[:, 0] ** 2)))
    rms_l_far = float(np.sqrt(np.mean(left[:, 1] ** 2)))
    rms_r_far = float(np.sqrt(np.mean(right[:, 0] ** 2)))
    rms_r_near = float(np.sqrt(np.mean(right[:, 1] ** 2)))

    assert rms_l_near > rms_l_far * 2.0
    assert rms_r_near > rms_r_far * 2.0

    # Verify fractional ITD delay shifts far ear rightwards by ~0.62 ms
    corr = np.correlate(left[:, 1], left[:, 0], mode="full")
    lag = int(np.argmax(corr)) - (left.shape[0] - 1)
    assert lag >= 10  # 0.00062 * 24000 ~= 14.9 samples

    close_l = float(np.sqrt(np.mean(close[:, 0] ** 2)))
    close_r = float(np.sqrt(np.mean(close[:, 1] ** 2)))
    assert abs(close_l - close_r) / max(close_l, close_r) < 0.08


def test_apply_binaural_wav_and_mp3_roundtrip():
    _, wav_bytes = _synthetic_voice_wav()
    same_bytes, same_ext = binaural.apply_binaural(wav_bytes, "wav", "")
    assert same_bytes == wav_bytes and same_ext == "wav"

    out_wav, out_ext = binaural.apply_binaural(wav_bytes, "wav", "right")
    assert out_ext == "wav"
    stereo_wav, sr = sf.read(io.BytesIO(out_wav), dtype="float32")
    assert sr == 24000 and stereo_wav.ndim == 2 and stereo_wav.shape[1] == 2
    assert np.sqrt(np.mean(stereo_wav[:, 1] ** 2)) > np.sqrt(np.mean(stereo_wav[:, 0] ** 2)) * 2.0

    import subprocess, shutil
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        mp3_proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "wav", "-i", "pipe:0", "-f", "mp3", "pipe:1"],
            input=wav_bytes, capture_output=True, check=True,
        )
        out_mp3, mp3_ext = binaural.apply_binaural(mp3_proc.stdout, "mp3", "left")
        assert mp3_ext == "mp3" and len(out_mp3) > 500
        dec = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "mp3", "-i", "pipe:0", "-f", "f32le", "pipe:1"],
            input=out_mp3, capture_output=True, check=True,
        )
        pcm = np.frombuffer(dec.stdout, dtype=np.float32).reshape(-1, 2)
        assert np.sqrt(np.mean(pcm[:, 0] ** 2)) > np.sqrt(np.mean(pcm[:, 1] ** 2)) * 1.8


def test_send_voice_tool_schema_and_ear_forwarding():
    tool = SendVoiceTool()
    assert tool.parameters_schema["properties"]["ear"]["enum"] == ["left", "right", "close"]
    assert "ear" in tool.pro_guide

    async def run():
        with patch.object(tool, "_generate_voice_async", new=AsyncMock()) as gen:
            res = await tool.execute("Come closer.", ear="left")
            await asyncio.sleep(0)
            assert res.extra_data["voice_ear"] == "left"
            assert gen.await_args.kwargs["ear"] == "left"

    asyncio.run(run())
