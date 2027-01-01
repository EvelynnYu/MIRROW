"""Local FFmpeg keyframe extraction, 2x2 contact sheet tiling, and audio analysis."""
from __future__ import annotations

from array import array
import base64
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageOps

_PTS_TIME_RE = re.compile(r"pts_time:([0-9]+(?:\.[0-9]+)?)")
_WINDOWS_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_PRESET_SPEC = {
    "economy": {"target_min": 8, "target_max": 12, "storyboard": True, "max_edge": 512, "cell_size": 512},
    "standard": {"target_min": 6, "target_max": 8, "storyboard": False, "max_edge": 1024, "cell_size": 0},
    "detailed": {"target_min": 10, "target_max": 14, "storyboard": False, "max_edge": 1280, "cell_size": 0},
}


def _run_subprocess(cmd: list[str], *, timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=_WINDOWS_NO_WINDOW,
    )


def _format_ts(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    return f"{sec // 60:02d}:{sec % 60:02d}"


def _format_label_ts(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    return f"{sec // 60:02d}m{sec % 60:02d}s"


def probe_video_info(video_path: str | Path) -> dict[str, Any]:
    """Read clip duration, resolution, and audio presence via ffprobe."""
    path = Path(video_path)
    if not path.is_file():
        raise FileNotFoundError(f"video file not found: {path}")
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        proc = _run_subprocess(
            [
                ffprobe,
                "-v", "error",
                "-show_entries", "format=duration:stream=codec_type,width,height",
                "-of", "json",
                str(path),
            ],
            timeout=20.0,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            try:
                data = json.loads(proc.stdout)
                streams = data.get("streams") or []
                video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
                has_audio = any(s.get("codec_type") == "audio" for s in streams)
                dur_raw = (data.get("format") or {}).get("duration")
                duration = float(dur_raw) if dur_raw is not None else 0.0
                return {
                    "duration_seconds": max(0.0, duration),
                    "width": int((video_stream or {}).get("width") or 0),
                    "height": int((video_stream or {}).get("height") or 0),
                    "has_audio": has_audio,
                }
            except (TypeError, ValueError, json.JSONDecodeError):
                pass
    try:
        import cv2  # type: ignore[import-untyped]

        cap = cv2.VideoCapture(str(path))
        try:
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
            frames = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
            w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
            duration = (frames / fps) if fps > 0 and frames > 0 else 0.0
            return {"duration_seconds": duration, "width": w, "height": h, "has_audio": False}
        finally:
            cap.release()
    except Exception:
        return {"duration_seconds": 0.0, "width": 0, "height": 0, "has_audio": False}


def _extract_scene_candidates(ffmpeg: str, video_path: Path, max_dur: float, work_dir: Path) -> list[tuple[float, Path]]:
    out_pattern = str(work_dir / "scene_%04d.png")
    proc = _run_subprocess(
        [
            ffmpeg,
            "-y",
            "-t", f"{max_dur:.2f}",
            "-i", str(video_path),
            "-vf", "select='gt(scene,0.22)',showinfo",
            "-vsync", "vfr",
            "-frames:v", "28",
            out_pattern,
        ],
        timeout=120.0,
    )
    if proc.returncode != 0:
        return []
    timestamps = [float(m.group(1)) for m in _PTS_TIME_RE.finditer(proc.stderr or "")]
    files = sorted(work_dir.glob("scene_*.png"))
    results: list[tuple[float, Path]] = []
    for idx, fpath in enumerate(files):
        ts = timestamps[idx] if idx < len(timestamps) else 0.0
        results.append((ts, fpath))
    return results


def _extract_frame_at(ffmpeg: str, video_path: Path, ts: float, out_path: Path) -> bool:
    proc = _run_subprocess(
        [
            ffmpeg,
            "-y",
            "-ss", f"{max(0.0, ts):.3f}",
            "-i", str(video_path),
            "-frames:v", "1",
            "-q:v", "2",
            str(out_path),
        ],
        timeout=25.0,
    )
    return proc.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 0


def _wav_peak_amplitude(wav_path: Path) -> float:
    """Return normalized peak amplitude (0.0–1.0) of a 16-bit PCM WAV file."""
    try:
        with wave.open(str(wav_path), "rb") as wf:
            if wf.getsampwidth() != 2 or wf.getnframes() <= 0:
                return 0.0
            samples = array("h")
            samples.frombytes(wf.readframes(wf.getnframes()))
            if not samples:
                return 0.0
            return max(abs(min(samples)), abs(max(samples))) / 32768.0
    except Exception:
        return 1.0


def _small_luma(img_path: Path) -> bytes:
    with Image.open(img_path) as im:
        return _small_luma_from_image(im)


def _small_luma_from_image(im: Image.Image) -> bytes:
    return im.convert("L").resize((24, 24), Image.Resampling.BILINEAR).tobytes()


def _mad(a: bytes, b: bytes) -> float:
    if not a or len(a) != len(b):
        return 255.0
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


def _stamp_frame(im: Image.Image, ts: float, total_dur: float, *, max_edge: int) -> Image.Image:
    rgb = im.convert("RGB")
    w, h = rgb.size
    if max(w, h) > max_edge:
        scale = max_edge / float(max(w, h))
        rgb = rgb.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS)
    draw = ImageDraw.Draw(rgb, "RGBA")
    label = f"{_format_ts(ts)} / {_format_ts(total_dur)}" if total_dur > 0 else _format_ts(ts)
    pad_x, pad_y = 10, 6
    bbox = draw.textbbox((0, 0), label)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    box_w = tw + pad_x * 2
    box_h = th + pad_y * 2
    draw.rectangle([10, 10, 10 + box_w, 10 + box_h], fill=(0, 0, 0, 175))
    draw.text((10 + pad_x, 10 + pad_y), label, fill=(255, 255, 255, 255))
    return rgb


def _make_contact_sheet(images: list[Image.Image], *, cell_size: int = 512) -> Image.Image:
    sheet = Image.new("RGB", (cell_size * 2, cell_size * 2), color=(18, 18, 22))
    for idx, frame in enumerate(images[:4]):
        contained = ImageOps.contain(frame, (cell_size, cell_size), method=Image.Resampling.LANCZOS)
        col = idx % 2
        row = idx // 2
        ox = col * cell_size + (cell_size - contained.width) // 2
        oy = row * cell_size + (cell_size - contained.height) // 2
        sheet.paste(contained, (ox, oy))
    return sheet


def _encode_png(im: Image.Image) -> tuple[str, str, int]:
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    raw = buf.getvalue()
    return (
        base64.b64encode(raw).decode("ascii"),
        hashlib.sha256(raw).hexdigest(),
        len(raw),
    )


def _assemble_keyframe_payload(
    candidates: list[tuple[float, bytes, Any]],
    *,
    loader,
    preset_key: str,
    target_count: int,
    total_dur: float,
    sampled_dur: float,
    has_audio: bool,
    capture_mode: str,
) -> dict[str, Any]:
    """Shared dedupe, thinning, timestamp overlay, storyboard tiling, and PNG encoding."""
    spec = _PRESET_SPEC[preset_key]
    candidates.sort(key=lambda item: item[0])

    deduped: list[tuple[float, Any, bytes]] = []
    min_keep = min(len(candidates), 3)
    for ts, luma, source_item in candidates:
        if (
            not deduped
            or _mad(deduped[-1][2], luma) >= 4.5
            or (len(candidates) - len(deduped) <= min_keep - len(deduped))
        ):
            deduped.append((ts, source_item, luma))

    selected = [(ts, item) for ts, item, _ in deduped]
    if len(selected) > target_count:
        step = (len(selected) - 1) / float(target_count - 1)
        indices = sorted({round(i * step) for i in range(target_count)})
        selected = [selected[i] for i in indices]

    stamped: list[tuple[float, Image.Image]] = []
    for ts, source_item in selected:
        with loader(source_item) as raw_im:
            stamped.append((ts, _stamp_frame(raw_im, ts, total_dur, max_edge=spec["max_edge"])))

    frames_out: list[dict[str, Any]] = []
    if spec["storyboard"]:
        groups = [stamped[i : i + 4] for i in range(0, len(stamped), 4)]
        sheet_total = len(groups)
        for idx, grp in enumerate(groups, 1):
            sheet_img = _make_contact_sheet([im for _, im in grp], cell_size=spec["cell_size"])
            b64, sha, nbytes = _encode_png(sheet_img)
            t_start, t_end = grp[0][0], grp[-1][0]
            label = f"video_sheet_{idx}_of_{sheet_total}_{_format_label_ts(t_start)}_{_format_label_ts(t_end)}"
            frames_out.append(
                {
                    "label": label,
                    "page": idx,
                    "total": sheet_total,
                    "timestamp_range_seconds": [round(t_start, 2), round(t_end, 2)],
                    "screenshot_base64": b64,
                    "screenshot_sha256": sha,
                    "screenshot_bytes": nbytes,
                    "ui_text": f"视频拼图 {idx}/{sheet_total}（时间 {_format_ts(t_start)}–{_format_ts(t_end)}）",
                }
            )
    else:
        frame_total = len(stamped)
        for idx, (ts, im) in enumerate(stamped, 1):
            b64, sha, nbytes = _encode_png(im)
            label = f"video_frame_{idx}_of_{frame_total}_{_format_label_ts(ts)}"
            frames_out.append(
                {
                    "label": label,
                    "page": idx,
                    "total": frame_total,
                    "timestamp_seconds": round(ts, 2),
                    "screenshot_base64": b64,
                    "screenshot_sha256": sha,
                    "screenshot_bytes": nbytes,
                    "ui_text": f"视频关键帧 {idx}/{frame_total}（时间 {_format_ts(ts)}）",
                }
            )

    return {
        "frames": frames_out,
        "raw_frame_count": len(stamped),
        "output_image_count": len(frames_out),
        "duration_seconds": round(total_dur, 2),
        "sampled_range_seconds": [0.0, round(sampled_dur, 2)],
        "preset": preset_key,
        "has_audio": has_audio,
        "capture_mode": capture_mode,
    }


def build_frames_from_screenshots(
    snapshots: list[tuple[float, bytes]],
    *,
    preset: str = "standard",
    total_duration: float = 0.0,
) -> dict[str, Any]:
    """Assemble timestamped keyframes/storyboards from PNG screencap bursts."""
    preset_key = preset if preset in _PRESET_SPEC else "standard"
    spec = _PRESET_SPEC[preset_key]
    target_count = 12 if (preset_key == "economy" and len(snapshots) > 8) else (
        8 if preset_key == "economy" else spec["target_max"]
    )
    candidates: list[tuple[float, bytes, bytes]] = []
    max_ts = 0.0
    for ts, raw_bytes in snapshots:
        if not raw_bytes:
            continue
        try:
            with Image.open(io.BytesIO(raw_bytes)) as im:
                luma = _small_luma_from_image(im)
            t_val = max(0.0, float(ts))
            max_ts = max(max_ts, t_val)
            candidates.append((t_val, luma, raw_bytes))
        except Exception:
            continue
    if not candidates:
        return {
            "frames": [],
            "raw_frame_count": 0,
            "output_image_count": 0,
            "duration_seconds": round(max(0.0, float(total_duration)), 2),
            "sampled_range_seconds": [0.0, 0.0],
            "preset": preset_key,
            "has_audio": False,
            "capture_mode": "screencap_timed",
        }
    total_dur = max(0.0, float(total_duration)) if total_duration > 0 else max_ts
    sampled_dur = max(max_ts, 0.0)
    return _assemble_keyframe_payload(
        candidates,
        loader=lambda raw_b: Image.open(io.BytesIO(raw_b)),
        preset_key=preset_key,
        target_count=target_count,
        total_dur=total_dur,
        sampled_dur=sampled_dur,
        has_audio=False,
        capture_mode="screencap_timed",
    )


def extract_keyframes(
    video_path: str | Path,
    *,
    preset: str = "standard",
    max_duration_seconds: int = 60,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Extract ordered timestamped keyframes (or 2x2 storyboards in economy mode)."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg_not_available")
    path = Path(video_path)
    preset_key = preset if preset in _PRESET_SPEC else "standard"
    spec = _PRESET_SPEC[preset_key]
    info = probe_video_info(path)
    total_dur = max(0.0, float(info["duration_seconds"]))
    sampled_dur = min(total_dur, float(max(5, int(max_duration_seconds)))) if total_dur > 0 else float(max_duration_seconds)

    if preset_key == "economy":
        target_count = 12 if sampled_dur > 45.0 else 8
    else:
        target_count = spec["target_max"] if sampled_dur >= 20.0 else max(4, min(spec["target_min"], max(2, int(round(sampled_dur)))))

    temp_ctx = None
    if output_dir is None:
        temp_ctx = tempfile.TemporaryDirectory(prefix="xhs_vid_frames_")
        work_dir = Path(temp_ctx.name)
    else:
        work_dir = Path(output_dir)
        work_dir.mkdir(parents=True, exist_ok=True)

    try:
        candidates = _extract_scene_candidates(ffmpeg, path, sampled_dur, work_dir)
        # Ensure temporal coverage across the sampled window so a steady talking-head
        # or slow-pan video still gets start/middle/end frames.
        if sampled_dur > 0:
            uniform_times = [
                round((sampled_dur * (i + 0.5)) / max(1, target_count), 3)
                for i in range(target_count)
            ]
        else:
            uniform_times = [0.5 * i for i in range(min(4, target_count))]

        for idx, t in enumerate(uniform_times):
            if any(abs(existing_t - t) < max(0.4, sampled_dur / (target_count * 2.2)) for existing_t, _ in candidates):
                continue
            out_file = work_dir / f"unif_{idx:04d}.png"
            if _extract_frame_at(ffmpeg, path, t, out_file):
                candidates.append((t, out_file))

        if not candidates:
            fallback_file = work_dir / "fallback_0000.png"
            if _extract_frame_at(ffmpeg, path, 0.0, fallback_file):
                candidates.append((0.0, fallback_file))

        packed = [(ts, _small_luma(fpath), fpath) for ts, fpath in candidates]
        return _assemble_keyframe_payload(
            packed,
            loader=lambda fpath: Image.open(fpath),
            preset_key=preset_key,
            target_count=target_count,
            total_dur=total_dur,
            sampled_dur=sampled_dur,
            has_audio=bool(info.get("has_audio")),
            capture_mode="screenrecord",
        )
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()


def analyze_video_audio(video_path: str | Path) -> dict[str, Any]:
    """Extract speech transcript and objective music structure when an audio stream exists."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return {
            "audio_scope": "ffmpeg_unavailable",
            "separation_mode": "none",
            "transcript": "",
            "transcript_segments": [],
            "music_analysis": None,
            "note": "未找到 ffmpeg，无法解析音频。",
        }
    path = Path(video_path)
    info = probe_video_info(path)
    if not info.get("has_audio"):
        return {
            "audio_scope": "no_audio_track",
            "separation_mode": "none",
            "transcript": "",
            "transcript_segments": [],
            "music_analysis": None,
            "note": "录屏文件不含音轨（adb screenrecord 仅录画面；如需采集手机内录原声可配置 scrcpy）。",
        }

    with tempfile.TemporaryDirectory(prefix="xhs_vid_audio_") as tmpdir:
        speech_wav = Path(tmpdir) / "speech_16k.wav"
        music_wav = Path(tmpdir) / "music_22k.wav"
        proc_s = _run_subprocess(
            [ffmpeg, "-y", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000", str(speech_wav)],
            timeout=90.0,
        )
        if proc_s.returncode != 0 or not speech_wav.is_file():
            return {
                "audio_scope": "audio_extract_failed",
                "separation_mode": "none",
                "transcript": "",
                "transcript_segments": [],
                "music_analysis": None,
                "note": "检测到音频流但提取失败。",
            }
        if _wav_peak_amplitude(speech_wav) < 1e-4:
            return {
                "audio_scope": "silent_audio_track",
                "separation_mode": "none",
                "transcript_status": "silent_audio",
                "transcript": "",
                "transcript_segments": [],
                "music_analysis": None,
                "note": "检测到音轨但全程静音（常见原因：专用手机处于勿扰/媒体静音时段、视频缓冲未出声或原视频无声）。",
            }
        proc_m = _run_subprocess(
            [ffmpeg, "-y", "-i", str(path), "-vn", "-ac", "1", "-ar", "22050", str(music_wav)],
            timeout=90.0,
        )

        has_separator = (
            importlib.util.find_spec("audio_separator") is not None
            or importlib.util.find_spec("demucs") is not None
        )
        separation_mode = "separator_available_direct_fallback" if has_separator else "direct_mixed_audio"

        segments_out: list[dict[str, Any]] = []
        transcript_lines: list[str] = []
        transcript_status = "skipped"
        if importlib.util.find_spec("faster_whisper") is not None:
            try:
                model = None
                model_source = "singleton_large_v3"
                try:
                    from voice_manager.stt_engine import _get_model as _get_shared_whisper_model

                    model = _get_shared_whisper_model()
                except Exception:
                    model = None
                if model is None:
                    from faster_whisper import WhisperModel  # type: ignore[import-untyped]

                    model_source = "fallback_small_or_tiny"
                    try:
                        model = WhisperModel("small", device="cpu", compute_type="int8", local_files_only=True)
                    except Exception:
                        model = WhisperModel("tiny", device="cpu", compute_type="int8", local_files_only=True)

                wav_duration_sec = float(info.get("duration_seconds") or 0.0)
                if wav_duration_sec <= 0.0 and speech_wav.is_file():
                    wav_duration_sec = max(0.0, (speech_wav.stat().st_size - 44) / 32000.0)
                beam = 1 if wav_duration_sec > 45.0 else 2

                def _collect_segments(use_vad: bool) -> None:
                    segs, _info = model.transcribe(str(speech_wav), beam_size=beam, vad_filter=use_vad)
                    for seg in segs:
                        if not use_vad and float(getattr(seg, "no_speech_prob", 0.0) or 0.0) >= 0.65:
                            continue
                        text = str(getattr(seg, "text", "") or "").strip()
                        if not text:
                            continue
                        s_t = float(getattr(seg, "start", 0.0) or 0.0)
                        e_t = float(getattr(seg, "end", s_t) or s_t)
                        segments_out.append({"start": round(s_t, 2), "end": round(e_t, 2), "text": text})
                        transcript_lines.append(f"[{_format_ts(s_t)}–{_format_ts(e_t)}] {text}")

                _collect_segments(True)
                # Only re-scan short clips when VAD filters everything out (e.g. soft voice-over under BGM);
                # long instrumental/music videos (>30s) skip the redundant second full CPU pass.
                if not segments_out and 1.0 < wav_duration_sec <= 30.0:
                    _collect_segments(False)
                transcript_status = f"ok:{model_source}" if transcript_lines else "no_speech_detected"
            except Exception as exc:
                transcript_status = f"whisper_unavailable:{type(exc).__name__}"
        else:
            transcript_status = "faster_whisper_not_installed"

        music_analysis: dict[str, Any] | None = None
        if proc_m.returncode == 0 and music_wav.is_file() and importlib.util.find_spec("librosa") is not None:
            try:
                import librosa  # type: ignore[import-untyped]
                from music_cochlea.structure_analyzer import analyze_audio_structure

                y, sr = librosa.load(str(music_wav), sr=22050, mono=True)
                raw_struct = analyze_audio_structure(y, sr) if len(y) >= sr else None
                if raw_struct:
                    music_analysis = {
                        "duration": raw_struct.get("duration"),
                        "bpm": raw_struct.get("bpm"),
                        "key": raw_struct.get("key"),
                        "key_confidence": raw_struct.get("key_confidence"),
                        "climax_sec": raw_struct.get("climax_sec"),
                        "texture": raw_struct.get("texture"),
                        "structure_summary": raw_struct.get("structure_summary"),
                    }
            except Exception:
                music_analysis = None

        transcript_text = "\n".join(transcript_lines)[:4000]
        return {
            "audio_scope": "analyzed",
            "separation_mode": separation_mode,
            "transcript_status": transcript_status,
            "transcript": transcript_text,
            "transcript_segments": segments_out[:80],
            "music_analysis": music_analysis,
            "note": (
                "已解析音轨人声转写与配乐结构。"
                if (transcript_text or music_analysis)
                else f"已提取音轨（转写状态：{transcript_status}）。"
            ),
        }
