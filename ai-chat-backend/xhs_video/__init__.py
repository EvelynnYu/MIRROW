"""Xiaohongshu dual-channel video reading package (local keyframes + Diandian AI)."""
from __future__ import annotations

from .config import (
    DEFAULT_CONFIG_PATH,
    FRAME_PRESETS,
    VideoReadingConfig,
    estimate_video_tokens,
    load_video_config,
    normalize_video_config,
    save_video_config,
    tool_availability,
    video_reading_allowed,
)
from .reader import extract_video_metadata, read_video_post
from .store import DEFAULT_DB_PATH, XhsVideoStore

__all__ = [
    "DEFAULT_CONFIG_PATH",
    "DEFAULT_DB_PATH",
    "FRAME_PRESETS",
    "VideoReadingConfig",
    "XhsVideoStore",
    "estimate_video_tokens",
    "extract_video_metadata",
    "load_video_config",
    "normalize_video_config",
    "read_video_post",
    "save_video_config",
    "tool_availability",
    "video_reading_allowed",
]
