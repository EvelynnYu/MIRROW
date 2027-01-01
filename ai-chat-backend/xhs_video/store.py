"""Durable first-read cache for extracted video observations."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .config import VideoReadingConfig, find_scrcpy, normalize_video_config

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB_PATH = ROOT / "events" / "xhs_video_reads.db"
ZONE = ZoneInfo("Asia/Shanghai")


def _norm_text(value: str) -> str:
    return " ".join(str(value or "").split()).strip()


class XhsVideoStore:
    """SQLite cache for extracted video observations keyed by video + channel signature."""

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _ensure_schema(conn: sqlite3.Connection) -> None:
        mode = conn.execute("PRAGMA auto_vacuum").fetchone()
        if mode is not None and int(mode[0]) == 0:
            conn.execute("PRAGMA auto_vacuum = INCREMENTAL")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS video_reads (
                cache_key TEXT PRIMARY KEY,
                video_identity TEXT NOT NULL,
                author TEXT NOT NULL,
                title TEXT NOT NULL,
                channel_signature TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                frames_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )"""
        )

    @staticmethod
    def make_video_identity(
        author: str,
        title: str,
        body: str,
        duration_seconds: int | None,
    ) -> str:
        raw = json.dumps(
            [
                "xhs-video-v1",
                _norm_text(author),
                _norm_text(title),
                _norm_text(body)[:500],
                int(duration_seconds) if isinstance(duration_seconds, int) and duration_seconds >= 0 else None,
            ],
            ensure_ascii=False,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def make_channel_signature(cfg: VideoReadingConfig | dict[str, Any]) -> str:
        normalized = normalize_video_config(cfg)
        audio_enabled = normalized.audio_analysis_enabled if normalized.frames_enabled else False
        payload: dict[str, Any] = {
            "frames": normalized.frames_enabled,
            "preset": normalized.frame_preset if normalized.frames_enabled else "",
            "max_dur": normalized.max_duration_seconds if normalized.frames_enabled else 0,
            "audio": audio_enabled,
            "diandian": normalized.diandian_enabled,
        }
        if audio_enabled:
            payload["audio_cap"] = "scrcpy" if find_scrcpy() else "none"
        return json.dumps(payload, sort_keys=True)

    @staticmethod
    def _cache_key(video_identity: str, channel_signature: str) -> str:
        return hashlib.sha256(f"{video_identity}|{channel_signature}".encode("utf-8")).hexdigest()

    @staticmethod
    def _is_stale_silent_audio_payload(payload: dict[str, Any], channel_signature: str) -> bool:
        """Detect older cached rows recorded during system mute/DND so audio can re-acquire."""
        try:
            sig = json.loads(channel_signature)
        except (TypeError, ValueError):
            sig = {}
        if not isinstance(sig, dict) or not sig.get("audio"):
            return False
        vr = payload.get("video_reading")
        if not isinstance(vr, dict):
            return False
        if vr.get("audio_scope") == "silent_audio_track":
            return True
        if not str(vr.get("audio_transcript") or "").strip():
            music = vr.get("music_analysis")
            if isinstance(music, dict):
                tex = music.get("texture") or {}
                if (
                    float(tex.get("brightness_hz") or 0.0) == 0.0
                    and float(tex.get("dynamic_contrast_db") or 0.0) == 0.0
                ):
                    return True
        return False

    def get_cached(self, video_identity: str, channel_signature: str) -> dict[str, Any] | None:
        if not self.db_path.is_file() or not video_identity:
            return None
        cache_key = self._cache_key(video_identity, channel_signature)
        with closing(self._connect()) as conn:
            self._ensure_schema(conn)
            row = conn.execute(
                "SELECT payload_json, frames_json, created_at FROM video_reads WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if not row:
                return None
            try:
                payload = json.loads(row["payload_json"])
                if not isinstance(payload, dict) or self._is_stale_silent_audio_payload(payload, channel_signature):
                    return None
                return {
                    "payload": payload,
                    "frames": json.loads(row["frames_json"]),
                    "created_at": row["created_at"],
                }
            except (TypeError, ValueError):
                return None

    def save_cached(
        self,
        video_identity: str,
        author: str,
        title: str,
        channel_signature: str,
        payload: dict[str, Any],
        frames: list[dict[str, Any]],
    ) -> None:
        if not video_identity:
            return
        cache_key = self._cache_key(video_identity, channel_signature)
        now_iso = datetime.now(ZONE).isoformat(timespec="seconds")
        with closing(self._connect()) as conn, conn:
            self._ensure_schema(conn)
            conn.execute(
                """INSERT INTO video_reads
                   (cache_key, video_identity, author, title, channel_signature, payload_json, frames_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(cache_key) DO UPDATE SET
                       payload_json = excluded.payload_json,
                       frames_json = excluded.frames_json,
                       created_at = excluded.created_at""",
                (
                    cache_key,
                    video_identity,
                    _norm_text(author)[:200],
                    _norm_text(title)[:200],
                    channel_signature,
                    json.dumps(payload, ensure_ascii=False),
                    json.dumps(frames, ensure_ascii=False),
                    now_iso,
                ),
            )
