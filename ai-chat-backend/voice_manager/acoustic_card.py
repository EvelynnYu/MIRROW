"""Offline objective acoustic measurements card (inspired by seven-ears).

Extracts signal-level voice measurements (pitch distribution, dynamic range,
HNR harmonics-to-noise ratio, spectral centroid, high-frequency breathiness share,
speech rate, pauses) with zero LLM cost and no speculative emotion claims.
"""
from __future__ import annotations

from typing import Iterable

import librosa
import numpy as np


def _estimate_hnr_db(
    y: np.ndarray,
    sr: int,
    f0: np.ndarray | None,
    voiced_flag: np.ndarray | None,
) -> float:
    """Estimate harmonics-to-noise ratio (dB) via normalized autocorrelation."""
    if sr <= 0 or y.size < max(64, int(0.05 * sr)):
        return 0.0
    frame_len = max(128, int(0.03 * sr))
    hop = max(64, int(0.015 * sr))
    min_lag = max(2, int(sr / 600.0))
    max_lag = min(frame_len - 2, int(sr / 65.0))
    if max_lag <= min_lag:
        return 0.0

    hnrs: list[float] = []
    window = np.hanning(frame_len).astype(np.float32)
    f0_arr = np.asarray(f0) if f0 is not None else None
    v_arr = np.asarray(voiced_flag, dtype=bool) if voiced_flag is not None else None

    for idx, start in enumerate(range(0, y.size - frame_len + 1, hop)):
        seg = y[start:start + frame_len] * window
        energy = float(np.dot(seg, seg))
        if energy <= 1e-8:
            continue
        if v_arr is not None and idx < v_arr.size and not bool(v_arr[idx]):
            continue
        ac = np.correlate(seg, seg, mode="full")[frame_len - 1:]
        if ac[0] <= 1e-9:
            continue
        lo, hi = min_lag, max_lag
        if f0_arr is not None and idx < f0_arr.size and np.isfinite(f0_arr[idx]) and f0_arr[idx] > 50:
            expected_lag = int(round(sr / float(f0_arr[idx])))
            lo = max(min_lag, expected_lag - 6)
            hi = min(max_lag, expected_lag + 6)
        if hi <= lo:
            continue
        peak = float(np.max(ac[lo:hi + 1])) / float(ac[0])
        peak = min(max(peak, 0.05), 0.999)
        hnrs.append(10.0 * np.log10(peak / (1.0 - peak)))
    if not hnrs:
        return 0.0
    return float(np.clip(np.median(hnrs), -5.0, 35.0))


def _pause_metrics(rms_db: np.ndarray, hop_length: int, sr: int, duration: float) -> tuple[int, int, float]:
    if rms_db.size == 0 or sr <= 0:
        return 0, 0, 0.0
    silence_thr = float(np.mean(rms_db)) - 6.0
    is_silent = rms_db < silence_thr
    pauses = 0
    long_pauses = 0
    longest = 0.0
    in_silence = False
    sil_start = 0.0
    for i, silent in enumerate(is_silent):
        t = i * hop_length / float(sr)
        if silent and not in_silence:
            in_silence = True
            sil_start = t
        elif not silent and in_silence:
            in_silence = False
            gap = t - sil_start
            if gap > 0.3:
                pauses += 1
                longest = max(longest, gap)
            if gap > 1.0:
                long_pauses += 1
    if in_silence:
        gap = duration - sil_start
        if gap > 0.3:
            pauses += 1
            longest = max(longest, gap)
        if gap > 1.0:
            long_pauses += 1
    return pauses, long_pauses, round(longest, 2)


def build_acoustic_card(
    y: np.ndarray,
    sr: int,
    *,
    f0: np.ndarray | None = None,
    voiced_flag: np.ndarray | None = None,
    baseline_hz: float | None = None,
    tail_trend: str = "",
) -> dict:
    """Compute a bounded dict of objective acoustic measurements."""
    arr = np.asarray(y, dtype=np.float32).flatten()
    if arr.size == 0 or sr <= 0:
        return {}
    duration = float(arr.size) / float(sr)
    if duration < 0.2:
        return {"duration_sec": round(duration, 2)}

    hop_length = 512
    rms = librosa.feature.rms(y=arr, hop_length=hop_length).flatten()
    rms_db = 20.0 * np.log10(np.maximum(rms, 1e-10))
    voiced_mask = rms_db > (float(np.mean(rms_db)) - 10.0)
    voiced_ratio = float(np.mean(voiced_mask)) if rms_db.size else 0.0

    active_db = rms_db[voiced_mask] if np.any(voiced_mask) else rms_db
    rms_db_mean = float(np.mean(active_db))
    rms_db_peak = float(np.max(active_db))
    dyn_range = float(np.percentile(active_db, 95) - np.percentile(active_db, 10)) if active_db.size >= 4 else 0.0

    if f0 is None or voiced_flag is None:
        f0, voiced_flag, _ = librosa.pyin(
            arr, fmin=librosa.note_to_hz("C2"), fmax=librosa.note_to_hz("C7"), sr=sr
        )
    f0_vals = np.asarray(f0)[np.asarray(voiced_flag, dtype=bool)] if f0 is not None and voiced_flag is not None else np.array([])
    f0_vals = f0_vals[np.isfinite(f0_vals) & (f0_vals > 0)]

    f0_mean = float(np.mean(f0_vals)) if f0_vals.size else 0.0
    f0_median = float(np.median(f0_vals)) if f0_vals.size else 0.0
    if f0_vals.size >= 4:
        semitones = 12.0 * np.log2(f0_vals / max(f0_median, 1e-6))
        f0_range_st = float(np.percentile(semitones, 95) - np.percentile(semitones, 5))
        f0_std_st = float(np.std(semitones))
    else:
        f0_range_st = 0.0
        f0_std_st = 0.0

    if not tail_trend:
        tail_trend = "neutral"
        if f0_vals.size > 10:
            split = int(f0_vals.size * 0.85)
            head_m = float(np.mean(f0_vals[:split]))
            tail_m = float(np.mean(f0_vals[split:]))
            if head_m > 0:
                diff = (tail_m - head_m) / head_m * 100.0
                tail_trend = "rising" if diff > 8.0 else "falling" if diff < -8.0 else "flat"

    baseline_delta_pct = None
    if baseline_hz and baseline_hz > 0 and f0_mean > 0:
        baseline_delta_pct = round((f0_mean - baseline_hz) / baseline_hz * 100.0, 1)

    centroid = librosa.feature.spectral_centroid(y=arr, sr=sr, hop_length=hop_length).flatten()
    cent_active = centroid[voiced_mask] if centroid.size == voiced_mask.size and np.any(voiced_mask) else centroid
    spectral_centroid_hz = float(np.mean(cent_active)) if cent_active.size else 0.0

    spec = np.abs(np.fft.rfft(arr)) ** 2
    freqs = np.fft.rfftfreq(arr.size, d=1.0 / sr)
    total_power = float(np.sum(spec))
    high_freq_ratio = float(np.sum(spec[freqs >= 3500.0]) / total_power) if total_power > 0 else 0.0

    hnr_db = _estimate_hnr_db(arr, sr, f0, voiced_flag)
    zcr = librosa.feature.zero_crossing_rate(y=arr, hop_length=hop_length).flatten()
    speech_rate = float(np.mean(zcr[voiced_mask]) * sr / hop_length) if np.any(voiced_mask) else 0.0
    pauses, long_pauses, longest_pause = _pause_metrics(rms_db, hop_length, sr, duration)

    return {
        "duration_sec": round(duration, 2),
        "voiced_ratio": round(voiced_ratio, 3),
        "f0_mean_hz": round(f0_mean, 1),
        "f0_median_hz": round(f0_median, 1),
        "f0_range_semitones": round(f0_range_st, 2),
        "f0_std_semitones": round(f0_std_st, 2),
        "baseline_delta_pct": baseline_delta_pct,
        "tail_trend": tail_trend,
        "rms_db_mean": round(rms_db_mean, 1),
        "rms_db_peak": round(rms_db_peak, 1),
        "dynamic_range_db": round(dyn_range, 1),
        "spectral_centroid_hz": round(spectral_centroid_hz, 0),
        "high_freq_ratio": round(high_freq_ratio, 3),
        "hnr_db": round(hnr_db, 1),
        "speech_rate_sps": round(speech_rate, 1),
        "pause_count": pauses,
        "long_pause_count": long_pauses,
        "longest_pause_sec": longest_pause,
    }


def format_acoustic_card(card: dict) -> str:
    """Format strictly objective acoustic measurements for Context Builder."""
    if not isinstance(card, dict) or not card:
        return ""
    dur = card.get("duration_sec", 0)
    if not dur or (card.get("f0_mean_hz", 0) <= 0 and card.get("rms_db_mean") is None):
        return f"时长 {dur}s" if dur else ""

    lines: list[str] = []
    f0_med = card.get("f0_median_hz") or card.get("f0_mean_hz") or 0
    pitch_bits: list[str] = []
    if f0_med > 0:
        span = card.get("f0_range_semitones", 0)
        pitch_bits.append(f"基频中位 {f0_med:.0f} Hz（音域跨度 {span:.1f} 半音）")
    delta = card.get("baseline_delta_pct")
    if delta is not None:
        sign = "+" if delta > 0 else ""
        pitch_bits.append(f"较个人基线 {sign}{delta:.1f}%")
    if card.get("rms_db_mean") is not None:
        pitch_bits.append(
            f"响度均值 {card['rms_db_mean']:.1f} dB / 峰值 {card.get('rms_db_peak', 0):.1f} dB（动态 {card.get('dynamic_range_db', 0):.1f} dB）"
        )
    if pitch_bits:
        lines.append("；".join(pitch_bits))

    timbre_bits: list[str] = []
    if card.get("hnr_db") is not None:
        timbre_bits.append(f"谐噪比 {card['hnr_db']:.1f} dB")
    if card.get("spectral_centroid_hz"):
        timbre_bits.append(f"谱质心 {card['spectral_centroid_hz']:.0f} Hz")
    if card.get("high_freq_ratio") is not None:
        timbre_bits.append(f"高频(>3.5kHz)占比 {round(card['high_freq_ratio'] * 100)}%")
    pauses = card.get("pause_count", 0)
    if pauses:
        longest = card.get("longest_pause_sec", 0)
        timbre_bits.append(f"停顿 {pauses} 次（最长 {longest:.1f}s）")
    if timbre_bits:
        lines.append("；".join(timbre_bits))
    return "\n".join(lines)
