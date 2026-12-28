import io
import sys
from pathlib import Path
from unittest.mock import patch

import numpy as np
import soundfile as sf

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from context_builder import ingredients
from music_cochlea import structure_analyzer
from music_system import materials
from voice_manager import acoustic_card, auditory_cortex, voice_cochlea


def _synthetic_speech_wav(sr: int = 16000) -> tuple[np.ndarray, bytes]:
    # Phrase 1 (1.0s) -> silence gap (0.5s) -> Phrase 2 (1.0s, higher pitch & amplitude)
    def phrase(f0_hz: float, dur: float, amp: float) -> np.ndarray:
        t = np.linspace(0.0, dur, int(sr * dur), endpoint=False, dtype=np.float32)
        wave = amp * (
            np.sin(2.0 * np.pi * f0_hz * t)
            + 0.45 * np.sin(2.0 * np.pi * 2.0 * f0_hz * t)
            + 0.25 * np.sin(2.0 * np.pi * 3.0 * f0_hz * t)
        )
        return wave.astype(np.float32)

    gap = np.zeros(int(sr * 0.65), dtype=np.float32)
    full = np.concatenate([phrase(220.0, 1.0, 0.22), gap, phrase(265.0, 1.0, 0.42)]).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, (np.clip(full, -0.95, 0.95) * 32767.0).astype(np.int16), sr, format="WAV", subtype="PCM_16")
    return full, buf.getvalue()


def test_acoustic_card_and_context_rendering():
    y, wav_bytes = _synthetic_speech_wav()
    card = acoustic_card.build_acoustic_card(y, 16000, baseline_hz=230.0)
    assert card["duration_sec"] > 2.3
    assert 200.0 <= card["f0_median_hz"] <= 285.0
    assert card["pause_count"] >= 1
    assert card["longest_pause_sec"] >= 0.45
    assert card["hnr_db"] > 5.0
    assert card["dynamic_range_db"] > 2.0

    text = acoustic_card.format_acoustic_card(card)
    assert "基频中位" in text and "谐噪比" in text and "停顿" in text

    with patch.object(voice_cochlea, "_load_baseline", return_value={"pitch_baseline": 230.0, "sample_count": 3}):
        prosody = auditory_cortex.analyze_prosody(wav_bytes)
    assert prosody.get("acoustic_card")
    assert "基频中位" in prosody.get("acoustic_card_text", "")

    voice_cochlea.set_current_prosody({**prosody, "message_id": "voice-card-test"})
    try:
        rendered = ingredients.build_voice_cochlea_section()
        assert "## 语音感知" in rendered
        assert "声学测读：" in rendered
        assert "谐噪比" in rendered
    finally:
        voice_cochlea.set_current_prosody(None)


def test_music_structure_analyzer_key_sections_climax_and_materials():
    sr = 22050

    def chord_section(freqs: list[float], dur: float, amp: float, with_clicks: bool = False) -> np.ndarray:
        t = np.linspace(0.0, dur, int(sr * dur), endpoint=False, dtype=np.float32)
        sig = np.zeros_like(t)
        for f in freqs:
            sig += amp * np.sin(2.0 * np.pi * f * t) / len(freqs)
        if with_clicks:
            step = int(sr * 0.5)  # 120 BPM impulses
            for idx in range(0, t.size - 120, step):
                sig[idx:idx + 120] += amp * 0.8 * np.hanning(120)
        return sig.astype(np.float32)

    # C major triad intro -> quiet Am/Dm verse -> loud C major chorus climax -> outro
    c_major = [261.63, 329.63, 392.00, 523.25]
    a_minor = [220.00, 261.63, 329.63, 440.00]
    track = np.concatenate([
        chord_section(c_major, 7.0, 0.14, with_clicks=False),
        chord_section(a_minor, 12.0, 0.18, with_clicks=False),
        chord_section(c_major, 12.0, 0.55, with_clicks=True),
        chord_section(c_major, 7.0, 0.14, with_clicks=False),
    ])

    result = structure_analyzer.analyze_audio_structure(track, sr)
    assert result["key"] in {"C major", "A minor"}
    assert result["key_confidence"] > 0.35
    assert 19.0 <= result["climax_sec"] <= 32.0
    assert len(result["structure"]) >= 3
    assert 0.0 < result["texture"]["harmonic_ratio"] <= 1.0
    assert "BPM" in result["structure_summary"] and "高潮" in result["structure_summary"]

    rich_summary = materials._objective_summary({"structure_summary": result["structure_summary"]})
    assert "高潮" in rich_summary and "织体" in rich_summary
    legacy_summary = materials._objective_summary({
        "bpm": 92,
        "key": "G",
        "segments": [{"avgEnergy": 0.1}, {"avgEnergy": 0.1}, {"avgEnergy": 0.1}],
    })
    assert "92 BPM" in legacy_summary and "调性 G" in legacy_summary
