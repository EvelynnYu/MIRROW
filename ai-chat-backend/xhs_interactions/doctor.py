"""Read-only environment & live-UI health doctor for Xiaohongshu automation."""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import re
import shutil
import xml.etree.ElementTree as ET
from typing import Any

from .ui_selectors import (
    COMMENT_LAYOUT_SUFFIX,
    VERIFICATION_MARKERS,
    VIDEO_PLAYER_DESCS,
    XHS_PACKAGE,
    XHS_SELECTORS_VERSION,
)


def diagnose_environment() -> dict[str, Any]:
    """Inspect local binaries & Python media deps without touching any phone or XHS."""
    from xhs_video.config import find_scrcpy, tool_availability

    media = tool_availability()
    adb_path = shutil.which("adb")
    pil_ok = importlib.util.find_spec("PIL") is not None
    tools = {
        "adb": bool(adb_path),
        "scrcpy": bool(find_scrcpy()),
        "ffmpeg": bool(media.get("ffmpeg_available")),
        "ffprobe": bool(media.get("ffprobe_available")),
        "faster_whisper": bool(media.get("faster_whisper_available")),
        "librosa": bool(media.get("librosa_available")),
        "pillow": pil_ok,
    }
    hints: list[str] = []
    if not tools["adb"]:
        hints.append("未找到 adb，请在系统 PATH 中安装 Android Platform Tools。")
    if not tools["scrcpy"]:
        hints.append("未找到 scrcpy，视频将回退 screenrecord/截屏（无内录原声）。")
    if not tools["ffmpeg"]:
        hints.append("未找到 ffmpeg，无法抽取视频关键帧或分离音轨。")
    if not tools["faster_whisper"]:
        hints.append("未安装 faster-whisper，视频语音不会做本地转写。")
    if not tools["librosa"]:
        hints.append("未安装 librosa，配乐不会做节拍/调式分析。")
    if not tools["pillow"]:
        hints.append("未安装 Pillow，多图批次压缩与拼图预处理不可用。")
    return {
        "selectors_version": XHS_SELECTORS_VERSION,
        "tools": tools,
        "all_core_ready": tools["adb"],
        "all_video_ready": all(tools.values()),
        "hints": hints,
        "audio_capture_note": media.get("audio_capture_note", ""),
    }


def diagnose_live_screen(raw_xml: str) -> dict[str, Any]:
    """Analyze a captured UI XML dump against current XHS selectors (pure, read-only)."""
    from xhs_publish.publisher import labels, nodes
    from .native import comment_rows, is_comment_layout_trigger, is_safe_back_editor
    from .post_navigation import _comment_entries, _screen_dims, note_material

    base: dict[str, Any] = {
        "selectors_version": XHS_SELECTORS_VERSION,
        "available": False,
        "screen_dims": None,
        "is_xhs": False,
        "is_video_detail": False,
        "note_kind": "",
        "has_note_material": False,
        "has_comment_layout": False,
        "comment_entry_count": 0,
        "comment_layout_trigger_count": 0,
        "comment_rows_count": 0,
        "is_safe_back_editor": False,
        "profile_id": "",
        "verification_blocked": False,
    }
    if not raw_xml or "<hierarchy" not in raw_xml:
        return base
    try:
        root = ET.fromstring(raw_xml)
    except (ET.ParseError, ValueError):
        return base
    rows = nodes(raw_xml)
    if not rows:
        return base
    w, h = _screen_dims(rows)
    lbls = labels(rows)
    ids = {r.get("resource-id") for r in rows if r.get("resource-id")}
    note = note_material(root, rows)
    has_video_player = any(
        r.get("class") == "android.view.ViewGroup"
        and r.get("content-desc") in VIDEO_PLAYER_DESCS
        and r.get("box", [0, 0, 0, 0])[3] > h * 0.8
        for r in rows
    )
    entries = _comment_entries(rows)
    trigger_count = sum(1 for r in rows if is_comment_layout_trigger(r, rows))
    pid_match = re.search(r"小红书号[：:]\s*([A-Za-z0-9_-]+)", " ".join(lbls))
    return {
        "selectors_version": XHS_SELECTORS_VERSION,
        "available": True,
        "screen_dims": [w, h],
        "is_xhs": any(r.get("package") == XHS_PACKAGE for r in rows),
        "is_video_detail": bool(note and note.get("note_kind") == "video" and has_video_player),
        "note_kind": str((note or {}).get("note_kind") or ("graphic" if note else "")),
        "has_note_material": bool(note),
        "has_comment_layout": any(rid.endswith(COMMENT_LAYOUT_SUFFIX) for rid in ids),
        "comment_entry_count": len(entries),
        "comment_layout_trigger_count": trigger_count,
        "comment_rows_count": len(comment_rows(root)),
        "is_safe_back_editor": is_safe_back_editor(rows),
        "profile_id": pid_match[1] if pid_match else "",
        "verification_blocked": any(marker in lbls for marker in VERIFICATION_MARKERS),
    }


async def run_doctor(*, live_ui: bool = False) -> dict[str, Any]:
    report: dict[str, Any] = {"environment": diagnose_environment()}
    if live_ui:
        from android_device_gateway.gateway import AdbDeviceGateway

        gw = AdbDeviceGateway()
        state = await gw.get_state()
        raw_xml = await gw.ui_dump() if state == "device" else ""
        report["device"] = {
            "connected": state == "device",
            "state": state or "disconnected",
            "live_ui": diagnose_live_screen(raw_xml),
        }
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="MIRROW Xiaohongshu read-only diagnostics")
    parser.add_argument("--live-ui", action="store_true", help="Inspect current phone screen UI without taps")
    args = parser.parse_args()
    report = asyncio.run(run_doctor(live_ui=args.live_ui))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
