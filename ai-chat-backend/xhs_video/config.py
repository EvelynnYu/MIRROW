"""Configuration, master toggle, and per-video token estimator for XHS video reading."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = ROOT / "events" / "xhs_browse_config.json"

FRAME_PRESETS = ("economy", "standard", "detailed")

_PRESET_ESTIMATES = {
    "economy": {
        "image_count_min": 2,
        "image_count_max": 3,
        "vision_tokens_min": 600,
        "vision_tokens_max": 2300,
        "label": "省流 2×2 拼图",
    },
    "standard": {
        "image_count_min": 6,
        "image_count_max": 8,
        "vision_tokens_min": 1800,
        "vision_tokens_max": 6120,
        "label": "标准单帧",
    },
    "detailed": {
        "image_count_min": 10,
        "image_count_max": 14,
        "vision_tokens_min": 3600,
        "vision_tokens_max": 11900,
        "label": "精细单帧",
    },
}


def _clamp_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        num = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, num))


@dataclass(frozen=True)
class VideoReadingConfig:
    """User-configurable dual-channel video reading settings."""

    enabled: bool = False
    frames_enabled: bool = True
    frame_preset: str = "standard"
    max_duration_seconds: int = 60
    audio_analysis_enabled: bool = False
    diandian_enabled: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def normalize_video_config(raw: Mapping[str, Any] | VideoReadingConfig | None) -> VideoReadingConfig:
    """Validate and clamp a raw config mapping into a VideoReadingConfig."""
    if isinstance(raw, VideoReadingConfig):
        raw = raw.to_dict()
    if not isinstance(raw, Mapping):
        return VideoReadingConfig()
    if "enabled" in raw:
        enabled = bool(raw.get("enabled"))
    elif "scope" in raw:
        enabled = str(raw.get("scope") or "off").strip().lower() != "off"
    else:
        enabled = False
    preset = str(raw.get("frame_preset") or "standard").strip().lower()
    if preset not in FRAME_PRESETS:
        preset = "standard"
    return VideoReadingConfig(
        enabled=enabled,
        frames_enabled=bool(raw.get("frames_enabled", True)),
        frame_preset=preset,
        max_duration_seconds=_clamp_int(raw.get("max_duration_seconds"), 60, 15, 300),
        audio_analysis_enabled=bool(raw.get("audio_analysis_enabled", False)),
        diandian_enabled=bool(raw.get("diandian_enabled", False)),
    )


def load_video_config(config_path: str | Path = DEFAULT_CONFIG_PATH) -> VideoReadingConfig:
    """Read ``video_reading`` from ``xhs_browse_config.json`` with safe ``disabled`` defaults."""
    path = Path(config_path)
    if not path.is_file():
        return VideoReadingConfig()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return VideoReadingConfig()
    if not isinstance(data, Mapping):
        return VideoReadingConfig()
    return normalize_video_config(data.get("video_reading"))


def save_video_config(
    raw: Mapping[str, Any] | VideoReadingConfig,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> VideoReadingConfig:
    """Atomically persist ``video_reading`` while preserving existing config keys."""
    cfg = normalize_video_config(raw)
    path = Path(config_path)
    existing: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = dict(loaded)
        except (OSError, ValueError):
            existing = {}
    existing["video_reading"] = cfg.to_dict()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp_path.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_path, path)
    return cfg


def video_reading_allowed(cfg: VideoReadingConfig, *, is_human_profile: bool = False) -> bool:
    """Check whether video posts may be opened and read under active master & channel switches."""
    del is_human_profile
    if not isinstance(cfg, VideoReadingConfig):
        cfg = normalize_video_config(cfg)
    return bool(cfg.enabled and (cfg.frames_enabled or cfg.diandian_enabled))


def estimate_video_tokens(cfg: VideoReadingConfig | Mapping[str, Any] | None) -> dict[str, Any]:
    """Compute a per-video estimated token range from active dual-channel settings."""
    cfg = normalize_video_config(cfg)
    channels: list[str] = []
    if not cfg.enabled or not (cfg.frames_enabled or cfg.diandian_enabled):
        return {
            "enabled": False,
            "channels": channels,
            "image_count_min": 0,
            "image_count_max": 0,
            "vision_tokens_min": 0,
            "vision_tokens_max": 0,
            "text_tokens_min": 0,
            "text_tokens_max": 0,
            "total_tokens_min": 0,
            "total_tokens_max": 0,
            "summary_label": "未开启（0 tokens，跳过视频）",
            "note": "保持跳过视频；现有图文浏览行为与消耗完全不变。",
        }

    img_min = img_max = 0
    vis_min = vis_max = 0
    txt_min = txt_max = 0

    if cfg.frames_enabled:
        preset = _PRESET_ESTIMATES[cfg.frame_preset]
        img_min = preset["image_count_min"]
        img_max = preset["image_count_max"]
        vis_min = preset["vision_tokens_min"]
        vis_max = preset["vision_tokens_max"]
        channels.append(f"本地抽帧（{preset['label']}）")
        if cfg.audio_analysis_enabled:
            txt_min += 200
            txt_max += 700
            channels.append("本地音轨转写与配乐分析")

    if cfg.diandian_enabled:
        txt_min += 250
        txt_max += 600
        channels.append("小红书「问点点」AI 摘要")

    total_min = vis_min + txt_min
    total_max = vis_max + txt_max
    img_part = f"，{img_min}–{img_max} 张图" if img_max else "，仅文本（0 张视觉图）"
    return {
        "enabled": True,
        "channels": channels,
        "image_count_min": img_min,
        "image_count_max": img_max,
        "vision_tokens_min": vis_min,
        "vision_tokens_max": vis_max,
        "text_tokens_min": txt_min,
        "text_tokens_max": txt_max,
        "total_tokens_min": total_min,
        "total_tokens_max": total_max,
        "summary_label": f"约 {total_min:,}–{total_max:,} tokens / 条{img_part}",
        "note": "按常见多模态视觉底座单图约 300–850 tokens 估算；同视频与同配置会命中本地缓存，重复查看不再重新读取。",
    }


def find_scrcpy() -> str | None:
    """Locate scrcpy executable in PATH or standard Windows package shims."""
    direct = shutil.which("scrcpy")
    if direct:
        return direct
    import os
    from pathlib import Path

    candidates: list[Path] = []
    scoop_root = os.environ.get("SCOOP")
    if scoop_root:
        candidates.append(Path(scoop_root) / "shims" / "scrcpy.exe")
    candidates.append(Path.home() / "scoop" / "shims" / "scrcpy.exe")
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        candidates.append(Path(local_app) / "Microsoft" / "WinGet" / "Links" / "scrcpy.exe")
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def tool_availability() -> dict[str, Any]:
    """Report local media tool readiness truthfully without starting any subprocesses."""
    ffmpeg_ok = bool(shutil.which("ffmpeg"))
    ffprobe_ok = bool(shutil.which("ffprobe"))
    scrcpy_ok = bool(find_scrcpy())
    whisper_ok = importlib.util.find_spec("faster_whisper") is not None
    librosa_ok = importlib.util.find_spec("librosa") is not None
    separator_ok = (
        importlib.util.find_spec("audio_separator") is not None
        or importlib.util.find_spec("demucs") is not None
    )
    if scrcpy_ok and ffmpeg_ok:
        note = "本机已安装 scrcpy 与 ffmpeg，可同步内录手机音频并做本地人声/旋律分析。"
    elif scrcpy_ok:
        note = "本机已安装 scrcpy，但缺少 ffmpeg，暂无法分离音轨做本地音频分析。"
    else:
        note = "当前仅用 adb 录屏/定时截屏采画面（不含内录音轨）；如需采集手机原声可额外安装 scrcpy，未捕获音轨时会如实标注。"
    return {
        "ffmpeg_available": ffmpeg_ok,
        "ffprobe_available": ffprobe_ok,
        "scrcpy_available": scrcpy_ok,
        "faster_whisper_available": whisper_ok,
        "librosa_available": librosa_ok,
        "audio_separator_available": separator_ok,
        "audio_capture_note": note,
    }
