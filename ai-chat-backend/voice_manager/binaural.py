"""Dual-ear spatial voice post-processing (ITD + ILD + head shadow + proximity warmth).

Adapted from binaural-voice DSP principles as an optional post-effect on synthesized
AI voice clips. Normal speaking turns (ear="") pass through byte-for-byte unchanged.
"""
from __future__ import annotations

import io
import logging
import os
import shutil
import subprocess
from typing import TYPE_CHECKING, Tuple

if TYPE_CHECKING:
    import numpy as np

logger = logging.getLogger(__name__)

VALID_EARS = frozenset({"left", "right", "close"})
_EAR_ALIASES = {
    "left": "left",
    "l": "left",
    "左": "left",
    "左耳": "left",
    "right": "right",
    "r": "right",
    "右": "right",
    "右耳": "right",
    "close": "close",
    "near": "close",
    "intimate": "close",
    "whisper": "close",
    "贴耳": "close",
    "凑近": "close",
    "center": "",
    "normal": "",
    "none": "",
    "正常": "",
}
_SUBPROCESS_FLAGS = 0x08000000 if os.name == "nt" else 0


def normalize_ear(ear: str | None) -> str:
    """Normalize optional spatial ear hint to '', 'left', 'right', or 'close'."""
    raw = str(ear or "").strip().lower()
    return _EAR_ALIASES.get(raw, "")


def _fractional_delay(samples: np.ndarray, delay_samples: float) -> np.ndarray:
    import numpy as np
    if delay_samples <= 0 or samples.size == 0:
        return samples.copy()
    idx = np.arange(samples.shape[0], dtype=np.float64)
    return np.interp(idx - delay_samples, idx, samples, left=0.0, right=0.0).astype(np.float32)


def _apply_proximity_warmth(samples: np.ndarray, sr: int, strength: float) -> np.ndarray:
    import numpy as np
    from scipy import signal
    if samples.size < 16 or sr <= 1000:
        return samples.copy()
    nyq = sr / 2.0
    low_cut = min(220.0 / nyq, 0.45)
    b_low, a_low = signal.butter(2, low_cut, btype="low")
    warm = signal.lfilter(b_low, a_low, samples)
    out = samples + warm * strength
    if nyq > 4200.0:
        b_pres, a_pres = signal.butter(2, [2800.0 / nyq, 4200.0 / nyq], btype="band")
        out = out + signal.lfilter(b_pres, a_pres, samples) * 0.08
    return out.astype(np.float32)


def _head_shadow(samples: np.ndarray, sr: int, cutoff_hz: float = 2800.0) -> np.ndarray:
    import numpy as np
    from scipy import signal
    if samples.size < 16 or sr <= 1000:
        return samples.copy()
    nyq = sr / 2.0
    norm = min(cutoff_hz / nyq, 0.48)
    b, a = signal.butter(2, norm, btype="low")
    return signal.lfilter(b, a, samples).astype(np.float32)


def apply_binaural_pcm(mono: np.ndarray, sr: int, ear: str) -> np.ndarray:
    """Process 1D mono float PCM into (N, 2) stereo binaural PCM."""
    import numpy as np
    canon = normalize_ear(ear)
    arr = np.asarray(mono, dtype=np.float32)
    if arr.ndim > 1:
        arr = np.mean(arr, axis=1).astype(np.float32)
    if arr.size == 0:
        return np.zeros((0, 2), dtype=np.float32)
    if not canon:
        return np.column_stack([arr, arr]).astype(np.float32)

    if canon == "close":
        warm = _apply_proximity_warmth(arr, sr, strength=0.30)
        left = warm
        right = _fractional_delay(warm, sr * 0.00018) * 0.98
        stereo = np.column_stack([left, right])
    else:
        near = _apply_proximity_warmth(arr, sr, strength=0.22)
        itd_samples = sr * 0.00062  # ~0.62 ms interaural time difference
        ild_gain = 10.0 ** (-7.5 / 20.0)  # -7.5 dB interaural level difference
        far = _fractional_delay(_head_shadow(arr, sr, cutoff_hz=2800.0), itd_samples) * ild_gain
        stereo = np.column_stack([near, far]) if canon == "left" else np.column_stack([far, near])

    peak = float(np.max(np.abs(stereo))) if stereo.size else 0.0
    if peak > 0.92:
        stereo = stereo * (0.92 / peak)
    return stereo.astype(np.float32)


def _ffmpeg_path() -> str | None:
    return shutil.which("ffmpeg")


def _decode_to_mono_44k(audio_bytes: bytes, ext: str) -> tuple[np.ndarray, int]:
    import numpy as np
    clean_ext = (ext or "mp3").lstrip(".").lower()
    if clean_ext == "wav":
        import soundfile as sf

        data, sr = sf.read(io.BytesIO(audio_bytes), dtype="float32")
        if data.ndim > 1:
            data = np.mean(data, axis=1).astype(np.float32)
        return np.asarray(data, dtype=np.float32), int(sr)

    ffmpeg = _ffmpeg_path()
    if not ffmpeg:
        raise RuntimeError("ffmpeg_unavailable")
    proc = subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error",
            "-f", clean_ext, "-i", "pipe:0",
            "-ac", "1", "-ar", "44100", "-f", "f32le", "pipe:1",
        ],
        input=audio_bytes,
        capture_output=True,
        timeout=30,
        creationflags=_SUBPROCESS_FLAGS,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError(f"ffmpeg_decode_failed:{proc.stderr.decode(errors='ignore')[:160]}")
    return np.frombuffer(proc.stdout, dtype=np.float32).copy(), 44100


def _encode_stereo(stereo: np.ndarray, sr: int, ext: str) -> tuple[bytes, str]:
    import numpy as np
    clean_ext = (ext or "mp3").lstrip(".").lower()
    if clean_ext == "wav":
        import soundfile as sf

        buf = io.BytesIO()
        clipped = np.clip(stereo * 32767.0, -32768, 32767).astype(np.int16)
        sf.write(buf, clipped, sr, format="WAV", subtype="PCM_16")
        return buf.getvalue(), "wav"

    ffmpeg = _ffmpeg_path()
    if not ffmpeg:
        raise RuntimeError("ffmpeg_unavailable")
    proc = subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error",
            "-f", "f32le", "-ar", str(sr), "-ac", "2", "-i", "pipe:0",
            "-c:a", "libmp3lame", "-b:a", "192k", "-f", "mp3", "pipe:1",
        ],
        input=np.asarray(stereo, dtype="<f4").tobytes(),
        capture_output=True,
        timeout=30,
        creationflags=_SUBPROCESS_FLAGS,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError(f"ffmpeg_encode_failed:{proc.stderr.decode(errors='ignore')[:160]}")
    return proc.stdout, "mp3"


def apply_binaural(audio_bytes: bytes, ext: str, ear: str | None) -> Tuple[bytes, str]:
    """Apply optional binaural stereo processing; leaves audio intact if disabled or DSP unavailable."""
    canon = normalize_ear(ear)
    if not canon or not audio_bytes:
        return audio_bytes, ext
    try:
        mono, sr = _decode_to_mono_44k(audio_bytes, ext)
        stereo = apply_binaural_pcm(mono, sr, canon)
        return _encode_stereo(stereo, sr, ext)
    except Exception as exc:
        logger.warning("双耳空间后处理跳过，回退原始合成音频: ear=%s err=%s", canon, exc)
        return audio_bytes, ext
