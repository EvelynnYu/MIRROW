"""Offline music structure, key-mode, climax, and texture analyzer (inspired by whale-listen)."""
from __future__ import annotations

import librosa
import numpy as np

# Krumhansl-Schmuckler tonal hierarchy weights (C through B)
_PITCH_CLASSES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
_MAJOR_PROFILE = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88], dtype=np.float64)
_MINOR_PROFILE = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17], dtype=np.float64)


def detect_key_mode(chroma: np.ndarray) -> tuple[str, float]:
    """Infer musical key & mode (major/minor) using Krumhansl-Schmuckler correlation."""
    arr = np.asarray(chroma, dtype=np.float64)
    if arr.ndim != 2 or arr.shape[0] != 12 or arr.shape[1] == 0:
        return "C major", 0.0
    vec = np.mean(arr, axis=1)
    if float(np.std(vec)) <= 1e-8:
        return "C major", 0.0

    best_score = -2.0
    second_score = -2.0
    best_label = "C major"
    for shift in range(12):
        for suffix, base in (("major", _MAJOR_PROFILE), ("minor", _MINOR_PROFILE)):
            rotated = np.roll(base, shift)
            corr = float(np.corrcoef(vec, rotated)[0, 1])
            if np.isnan(corr):
                corr = -1.0
            if corr > best_score:
                second_score = best_score
                best_score = corr
                best_label = f"{_PITCH_CLASSES[shift]} {suffix}"
            elif corr > second_score:
                second_score = corr

    confidence = float(np.clip(best_score * 0.75 + (best_score - second_score) * 1.5, 0.0, 1.0))
    return best_label, round(confidence, 3)


def _checkerboard_novelty(features: np.ndarray, kernel_radius: int = 8) -> np.ndarray:
    """Compute diagonal self-similarity checkerboard novelty curve across feature frames."""
    n = features.shape[1]
    if n < 6:
        return np.zeros(n, dtype=np.float64)
    norms = np.linalg.norm(features, axis=0, keepdims=True) + 1e-8
    normed = features / norms
    sim = np.clip(normed.T @ normed, -1.0, 1.0)

    r = min(kernel_radius, max(2, n // 4))
    span = np.arange(-r, r + 1)
    grid_x, grid_y = np.meshgrid(span, span, indexing="ij")
    sign = np.where((grid_x < 0) == (grid_y < 0), 1.0, -1.0)
    gauss = np.exp(-(grid_x ** 2 + grid_y ** 2) / max(1.0, 0.5 * (r ** 2)))
    kernel = sign * gauss
    kernel -= np.mean(kernel)

    novelty = np.zeros(n, dtype=np.float64)
    size = 2 * r + 1
    padded = np.pad(sim, ((r, r), (r, r)), mode="edge")
    for idx in range(n):
        patch = padded[idx:idx + size, idx:idx + size]
        novelty[idx] = max(0.0, float(np.sum(patch * kernel)))
    max_val = float(np.max(novelty))
    return novelty / max_val if max_val > 1e-8 else novelty


def _segment_song(chroma: np.ndarray, mfcc: np.ndarray, rms: np.ndarray, sr: int, hop_length: int, duration: float) -> list[dict]:
    """Detect 3-7 structural sections using chroma+MFCC novelty and label objectively."""
    n_frames = rms.size
    if n_frames == 0 or duration <= 0:
        return []

    # Aggregate into ~0.5s analysis frames for stable boundary detection
    step_frames = max(1, int(round(0.5 * sr / hop_length)))
    blocks = max(1, n_frames // step_frames)
    c_blk = np.column_stack([
        np.mean(chroma[:, i * step_frames:(i + 1) * step_frames], axis=1)
        for i in range(blocks)
    ])
    m_blk = np.column_stack([
        np.mean(mfcc[1:7, i * step_frames:(i + 1) * step_frames], axis=1)
        for i in range(blocks)
    ])
    r_blk = np.array([
        float(np.mean(rms[i * step_frames:(i + 1) * step_frames]))
        for i in range(blocks)
    ])
    c_norm = c_blk / (np.linalg.norm(c_blk, axis=0, keepdims=True) + 1e-8)
    m_norm = m_blk / (np.linalg.norm(m_blk, axis=0, keepdims=True) + 1e-8)
    stacked = np.vstack([c_norm * 1.3, m_norm * 0.7])

    novelty = _checkerboard_novelty(stacked, kernel_radius=max(3, min(10, blocks // 6)))
    min_gap_blocks = max(4, int(round(max(8.0, duration * 0.11) / 0.5)))

    peaks: list[int] = []
    if blocks >= 10:
        thr = max(0.28, float(np.mean(novelty) + 0.65 * np.std(novelty)))
        cand = [
            i for i in range(2, blocks - 2)
            if novelty[i] >= thr and novelty[i] >= novelty[i - 1] and novelty[i] >= novelty[i + 1]
        ]
        cand.sort(key=lambda idx: novelty[idx], reverse=True)
        for idx in cand:
            if all(abs(idx - prev) >= min_gap_blocks for prev in peaks):
                peaks.append(idx)
            if len(peaks) >= 5:
                break
        peaks.sort()

    bounds = [0, *peaks, blocks]
    if len(bounds) <= 3 and duration >= 18.0:
        count = 4 if duration >= 45.0 else 3
        bounds = [int(round(i * blocks / count)) for i in range(count + 1)]

    sections: list[dict] = []
    block_dur = duration / float(blocks)
    mean_energies: list[float] = []
    section_chromas: list[np.ndarray] = []

    for i in range(len(bounds) - 1):
        b0, b1 = bounds[i], bounds[i + 1]
        if b1 <= b0:
            continue
        f0 = b0 * step_frames
        f1 = min(n_frames, b1 * step_frames) if i < len(bounds) - 2 else n_frames
        seg_rms = rms[f0:f1] if f1 > f0 else rms[b0:b1]
        avg_e = float(np.mean(seg_rms)) if seg_rms.size else 0.0
        max_e = float(np.max(seg_rms)) if seg_rms.size else 0.0
        mean_energies.append(avg_e)
        section_chromas.append(np.mean(c_norm[:, b0:b1], axis=1))
        sections.append({
            "start": round(b0 * block_dur, 1),
            "end": round(duration if i == len(bounds) - 2 else b1 * block_dur, 1),
            "avgEnergy": round(avg_e, 4),
            "maxEnergy": round(max_e, 4),
        })

    if not sections:
        return []

    global_med_e = float(np.median(mean_energies))
    high_thr = max(float(np.percentile(mean_energies, 70)), global_med_e * 1.12)
    letters = "ABCDE"
    group_protos: list[np.ndarray] = []

    for idx, sec in enumerate(sections):
        vec = section_chromas[idx]
        v_norm = float(np.linalg.norm(vec)) + 1e-8
        assigned_group = ""
        for g_idx, proto in enumerate(group_protos):
            sim = float(np.dot(vec, proto)) / (v_norm * (float(np.linalg.norm(proto)) + 1e-8))
            if sim >= 0.88:
                assigned_group = letters[g_idx]
                break
        if not assigned_group:
            group_idx = min(len(group_protos), len(letters) - 1)
            if len(group_protos) < len(letters):
                group_protos.append(vec)
            assigned_group = letters[group_idx]

        sec_len = sec["end"] - sec["start"]
        e = sec["avgEnergy"]
        if idx == 0 and len(sections) >= 3 and e < global_med_e * 0.92 and sec_len <= duration * 0.25:
            label = "前奏"
        elif idx == len(sections) - 1 and len(sections) >= 3 and e < global_med_e * 0.92:
            label = "尾奏"
        elif e >= high_thr:
            label = "高潮/副歌"
        elif idx >= 2 and assigned_group != sections[0].get("group") and len(sections) >= 4 and e >= global_med_e * 0.85:
            label = "桥段" if idx == len(sections) - 2 and sec_len <= duration * 0.22 else "主歌"
        else:
            label = "主歌"
        sec["group"] = assigned_group
        sec["label"] = label

    return sections


def _format_structure_summary(
    *,
    bpm: float,
    key: str,
    key_conf: float,
    climax_sec: float,
    harmonic_ratio: float,
    brightness_hz: float,
    sections: list[dict],
) -> str:
    texture_kind = (
        "旋律主导" if harmonic_ratio >= 0.65
        else "节奏打击感强" if harmonic_ratio <= 0.42
        else "旋律与节奏均衡"
    )
    perc_pct = max(0, 100 - round(harmonic_ratio * 100))
    sec_text = " -> ".join(f"{s['label']} {s['start']:.0f}-{s['end']:.0f}s" for s in sections[:6])
    parts = [
        f"约 {round(bpm)} BPM · {key}（匹配度 {key_conf:.2f}）",
        f"织体 {texture_kind}（谐音{round(harmonic_ratio * 100)}%/打击{perc_pct}%，明亮度 {brightness_hz:.0f} Hz）",
        f"高潮约在 {climax_sec:.1f}s",
    ]
    if sec_text:
        parts.append(f"段落 {sec_text}")
    return " | ".join(parts)[:450]


def analyze_audio_structure(y: np.ndarray, sr: int) -> dict:
    """Analyze BPM, key/mode, structural sections, climax, and HPSS texture from audio samples."""
    arr = np.asarray(y, dtype=np.float32).flatten()
    if arr.size == 0 or sr <= 0:
        return {}
    duration = float(arr.size) / float(sr)
    hop_length = 512

    tempo_raw = librosa.beat.beat_track(y=arr, sr=sr, hop_length=hop_length)[0]
    bpm = float(np.squeeze(tempo_raw)) if np.size(tempo_raw) else 0.0

    y_harm, y_perc = librosa.effects.hpss(arr, margin=2.0)
    e_h = float(np.sum(y_harm.astype(np.float64) ** 2))
    e_p = float(np.sum(y_perc.astype(np.float64) ** 2))
    harm_ratio = e_h / (e_h + e_p) if (e_h + e_p) > 0 else 0.5
    perc_ratio = 1.0 - harm_ratio

    chroma = librosa.feature.chroma_stft(y=y_harm, sr=sr, hop_length=hop_length)
    key, key_conf = detect_key_mode(chroma)
    mfcc = librosa.feature.mfcc(y=arr, sr=sr, n_mfcc=8, hop_length=hop_length)
    rms = librosa.feature.rms(y=arr, hop_length=hop_length)[0]

    centroid = librosa.feature.spectral_centroid(y=arr, sr=sr, hop_length=hop_length).flatten()
    brightness_hz = float(np.mean(centroid)) if centroid.size else 0.0

    spec = np.abs(librosa.stft(arr, hop_length=hop_length)) ** 2
    freqs = librosa.fft_frequencies(sr=sr)
    total_spec = float(np.sum(spec))
    vocal_mask = (freqs >= 300.0) & (freqs <= 3400.0)
    vocal_band_ratio = float(np.sum(spec[vocal_mask, :]) / total_spec) if total_spec > 0 else 0.0

    rms_db = 20.0 * np.log10(np.maximum(rms, 1e-10))
    active_db = rms_db[rms_db > float(np.mean(rms_db)) - 15.0]
    dyn_contrast = float(np.percentile(active_db, 90) - np.percentile(active_db, 15)) if active_db.size >= 4 else 0.0

    # Climax: center of peak rolling ~4s RMS window
    win_frames = max(1, int(round(4.0 * sr / hop_length)))
    if rms.size >= win_frames:
        kernel = np.ones(win_frames, dtype=np.float64) / float(win_frames)
        smooth_rms = np.convolve(rms.astype(np.float64), kernel, mode="valid")
        peak_idx = int(np.argmax(smooth_rms)) + win_frames // 2
    else:
        peak_idx = int(np.argmax(rms)) if rms.size else 0
    climax_sec = round(min(duration, peak_idx * hop_length / float(sr)), 1)
    climax_ratio = round(climax_sec / max(duration, 0.1), 3)

    sections = _segment_song(chroma, mfcc, rms, sr, hop_length, duration)
    summary = _format_structure_summary(
        bpm=bpm,
        key=key,
        key_conf=key_conf,
        climax_sec=climax_sec,
        harmonic_ratio=harm_ratio,
        brightness_hz=brightness_hz,
        sections=sections,
    )
    return {
        "duration": round(duration, 1),
        "bpm": round(bpm),
        "key": key,
        "key_confidence": key_conf,
        "climax_sec": climax_sec,
        "climax_ratio": climax_ratio,
        "structure": sections,
        "texture": {
            "harmonic_ratio": round(harm_ratio, 3),
            "percussive_ratio": round(perc_ratio, 3),
            "brightness_hz": round(brightness_hz, 0),
            "vocal_band_ratio": round(vocal_band_ratio, 3),
            "dynamic_contrast_db": round(dyn_contrast, 1),
        },
        "structure_summary": summary,
    }
