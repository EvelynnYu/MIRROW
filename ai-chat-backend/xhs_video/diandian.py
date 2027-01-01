"""Native UIAutomator flow for Xiaohongshu's built-in '问点点' video summary."""
from __future__ import annotations

import asyncio
import re
from typing import Any, Callable

from .config import VideoReadingConfig, normalize_video_config
from .store import XhsVideoStore

DIANDIAN_PROMPT = "请客观总结这个视频的画面内容和主要信息"
DIANDIAN_SOURCE_TAG = "来源：小红书内置助手「点点」的视频摘要（第三方转述，非 AI 亲眼看画面或亲耳听原声）"

_XHS_PKG = "com.xingin.xhs"
_BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2006\ufeff\ufffc]+")


def _same_package(node) -> bool:
    return (node.get("package") or "") in {"", _XHS_PKG}

_IGNORED_CHROME_EXACT = frozenset({
    "点点",
    "内容由AI生成",
    "对视频总结或提问...",
    "对视频总结或提问…",
    "发消息或按住说话...",
    "发消息或按住说话…",
    "复制",
    "重新生成",
    "赞",
    "踩",
    "分享",
    "拍照",
    "展开",
    "收起",
})


def _clean_text(value: str) -> str:
    cleaned = _ZERO_WIDTH_RE.sub("", str(value or ""))
    lines = [re.sub(r"[ \t\u00a0]+", " ", line).strip() for line in cleaned.splitlines()]
    return "\n".join(line for line in lines if line)


def _node_bounds(node) -> tuple[int, int, int, int] | None:
    m = _BOUNDS_RE.fullmatch((node.get("bounds") or "").strip())
    if not m:
        return None
    x1, y1, x2, y2 = (int(m[i]) for i in range(1, 5))
    if x2 <= x1 or y2 <= y1:
        return None
    return (x1, y1, x2, y2)


def find_share_button(snapshot) -> tuple[int, int, int, int] | None:
    """Locate the native '分享' button on a video detail screen."""
    if not snapshot or not snapshot.available:
        return None
    candidates: list[tuple[int, int, int, int]] = []
    for node in snapshot.root.iter("node"):
        if not _same_package(node):
            continue
        desc = (node.get("content-desc") or "").strip()
        txt = (node.get("text") or "").strip()
        if desc != "分享" and txt != "分享":
            continue
        b = _node_bounds(node)
        if b is None:
            continue
        if node.get("clickable", "false").lower() == "true":
            candidates.insert(0, b)
        else:
            candidates.append(b)
    return candidates[0] if candidates else None


def find_diandian_button(snapshot) -> tuple[int, int, int, int] | None:
    """Locate '问点点' in the share sheet.

    On current XHS builds this Button carries ``clickable="false"``, so we tap its
    exact native bounds directly rather than walking up parents.
    """
    if not snapshot or not snapshot.available:
        return None
    for node in snapshot.root.iter("node"):
        if not _same_package(node):
            continue
        desc = (node.get("content-desc") or "").strip()
        txt = (node.get("text") or "").strip()
        if desc == "问点点" or txt == "问点点":
            b = _node_bounds(node)
            if b is not None:
                return b
    return None


def is_diandian_overlay(snapshot) -> bool:
    """Return True when the native '点点' half-screen AI sheet is visible."""
    if not snapshot or not snapshot.available:
        return False
    labels = set()
    has_diandian_prompt_hint = False
    for node in snapshot.root.iter("node"):
        if not _same_package(node):
            continue
        for attr in ("text", "content-desc"):
            val = (node.get(attr) or "").strip()
            if val:
                labels.add(val)
        if node.get("class") == "android.widget.EditText":
            hint_val = (node.get("text") or node.get("hint") or "").strip()
            if "对视频总结或提问" in hint_val:
                has_diandian_prompt_hint = True
    has_header = "点点" in labels
    has_footer = (
        "内容由AI生成" in labels
        or "发消息或按住说话..." in labels
        or "发消息或按住说话…" in labels
        or has_diandian_prompt_hint
    )
    return bool(has_header and has_footer)


def has_any_editor(snapshot) -> bool:
    if not snapshot or not snapshot.available:
        return False
    return any(node.get("class") == "android.widget.EditText" for node in snapshot.root.iter("node"))


def find_diandian_editor(snapshot) -> tuple[int, int, int, int] | None:
    if not snapshot or not snapshot.available:
        return None
    editors: list[tuple[bool, tuple[int, int, int, int]]] = []
    for node in snapshot.root.iter("node"):
        if node.get("class") != "android.widget.EditText":
            continue
        if not _same_package(node):
            continue
        b = _node_bounds(node)
        if b is None:
            continue
        hint = (node.get("text") or "") + " " + (node.get("hint") or "")
        editors.append(("对视频总结或提问" in hint, b))
    if not editors:
        return None
    preferred = [b for is_pref, b in editors if is_pref]
    return preferred[0] if preferred else editors[0][1]


def find_diandian_send_button(snapshot, editor_box: tuple[int, int, int, int]) -> tuple[int, int, int, int] | None:
    """Find the rightmost clickable send control aligned to the right of the editor."""
    if not snapshot or not snapshot.available or not editor_box:
        return None
    ex1, ey1, ex2, ey2 = editor_box
    candidates: list[tuple[int, int, int, int]] = []
    for node in snapshot.root.iter("node"):
        if not _same_package(node):
            continue
        if node.get("clickable", "false").lower() != "true":
            continue
        if node.get("class") not in {"android.widget.ImageView", "android.widget.Button"}:
            continue
        b = _node_bounds(node)
        if b is None:
            continue
        x1, y1, x2, y2 = b
        # Right of editor box and vertically overlapping its row band.
        if x1 >= ex2 - 20 and y1 <= ey2 + 30 and y2 >= ey1 - 30:
            candidates.append(b)
    if not candidates:
        return None
    candidates.sort(key=lambda b: b[2], reverse=True)
    return candidates[0]


def is_diandian_reply_complete(snapshot) -> bool:
    if not is_diandian_overlay(snapshot):
        return False
    labels = set()
    for node in snapshot.root.iter("node"):
        if not _same_package(node):
            continue
        for attr in ("text", "content-desc"):
            val = (node.get(attr) or "").strip()
            if val:
                labels.add(val)
    return ("发消息或按住说话..." in labels or "发消息或按住说话…" in labels or "拍照" in labels)


def extract_diandian_reply(snapshot, prompt_sent: str = DIANDIAN_PROMPT) -> str:
    """Extract cleaned Diandian answer text from the active overlay."""
    if not snapshot or not snapshot.available:
        return ""
    header_bottom = 0
    footer_top = snapshot.height or 2290
    for node in snapshot.root.iter("node"):
        if not _same_package(node):
            continue
        txt = _clean_text(node.get("text") or "")
        desc = _clean_text(node.get("content-desc") or "")
        b = _node_bounds(node)
        if b is None:
            continue
        if txt == "点点" or desc == "点点":
            header_bottom = max(header_bottom, b[3])
        if txt.startswith("笔记 |") or txt.startswith("笔记|"):
            header_bottom = max(header_bottom, b[3])
        if txt in {"内容由AI生成", "发消息或按住说话...", "发消息或按住说话…"} or desc == "拍照":
            footer_top = min(footer_top, b[1])
        if node.get("class") == "android.widget.EditText":
            footer_top = min(footer_top, b[1])

    norm_prompt = _clean_text(prompt_sent)
    chunks: list[str] = []
    seen: set[str] = set()
    for node in snapshot.root.iter("node"):
        if not _same_package(node):
            continue
        if node.get("class") != "android.widget.TextView":
            continue
        b = _node_bounds(node)
        if b is None:
            continue
        if b[1] < header_bottom or b[1] >= footer_top:
            continue
        raw_text = _clean_text(node.get("text") or "")
        if not raw_text:
            continue
        if raw_text in _IGNORED_CHROME_EXACT or raw_text == norm_prompt:
            continue
        if raw_text.startswith("笔记 |") or raw_text.startswith("笔记|"):
            continue
        if len(raw_text) < 4 and raw_text not in seen:
            continue
        if raw_text not in seen:
            seen.add(raw_text)
            chunks.append(raw_text)
    return "\n\n".join(chunks).strip()[:4000]


def _center(box: tuple[int, int, int, int]) -> tuple[str, str]:
    return str((box[0] + box[2]) // 2), str((box[1] + box[3]) // 2)


async def _default_compose(serial: str, editor_box: tuple[int, int, int, int], text: str) -> bool:
    from xhs_publish.device import PublishDevice

    dev = PublishDevice(serial=serial)
    return await dev.compose_message(editor_box, text)


async def _dismiss_diandian_overlay(source, serial: str, current_snap) -> None:
    snap = current_snap
    for _ in range(3):
        if snap is not None and snap.available and not is_diandian_overlay(snap) and not has_any_editor(snap):
            return
        res = await source._run_device(serial, "shell", "input", "keyevent", "KEYCODE_BACK")
        if res is None or res.returncode != 0:
            return
        await source._sleeper(max(0.5, float(getattr(source, "post_wait_seconds", 1.0)) * 0.7))
        snap = await source._dump_ui(serial)


async def query_diandian_summary(
    source,
    serial: str,
    detail_snapshot,
    *,
    store: XhsVideoStore | None = None,
    cfg: VideoReadingConfig | None = None,
    video_identity: str = "",
    compose_fn: Callable[[tuple[int, int, int, int], str], Any] | None = None,
    max_wait_seconds: float = 18.0,
) -> dict[str, Any]:
    """Ask Xiaohongshu built-in '问点点' for a summary and return to video detail cleanly."""
    del store, video_identity
    cfg = normalize_video_config(cfg)
    del cfg

    share_box = find_share_button(detail_snapshot)
    if not share_box:
        return {"status": "failed", "summary": "", "source_note": "", "error": "share_button_not_found"}

    overlay_opened = False
    latest_snap = detail_snapshot
    try:
        tap_share = await source._run_device(serial, "shell", "input", "tap", *_center(share_box))
        if tap_share is None or tap_share.returncode != 0:
            return {"status": "failed", "summary": "", "source_note": "", "error": "tap_share_failed"}
        await source._sleeper(max(0.8, getattr(source, "post_wait_seconds", 1.2) * 0.8))
        share_snap = await source._dump_ui(serial)
        latest_snap = share_snap
        guard = source._guard_snapshot(share_snap)
        if guard:
            return {"status": "failed", "summary": "", "source_note": "", "error": guard, "guard": guard}

        diandian_box = find_diandian_button(share_snap)
        if not diandian_box:
            # Close share sheet before returning so the caller stays on video detail.
            await source._run_device(serial, "shell", "input", "keyevent", "KEYCODE_BACK")
            await source._sleeper(0.6)
            return {"status": "failed", "summary": "", "source_note": "", "error": "diandian_button_not_found"}

        tap_dd = await source._run_device(serial, "shell", "input", "tap", *_center(diandian_box))
        if tap_dd is None or tap_dd.returncode != 0:
            return {"status": "failed", "summary": "", "source_note": "", "error": "tap_diandian_failed"}
        await source._sleeper(max(1.0, getattr(source, "post_wait_seconds", 1.2)))
        dd_snap = await source._dump_ui(serial)
        latest_snap = dd_snap
        guard = source._guard_snapshot(dd_snap)
        if guard:
            return {"status": "failed", "summary": "", "source_note": "", "error": guard, "guard": guard}
        if not is_diandian_overlay(dd_snap):
            return {"status": "failed", "summary": "", "source_note": "", "error": "diandian_overlay_not_confirmed"}
        overlay_opened = True

        editor_box = find_diandian_editor(dd_snap)
        if not editor_box:
            return {"status": "failed", "summary": "", "source_note": "", "error": "diandian_editor_not_found"}

        if compose_fn is not None:
            composed = await compose_fn(editor_box, DIANDIAN_PROMPT)
        else:
            composed = await _default_compose(serial, editor_box, DIANDIAN_PROMPT)
        if not composed:
            return {"status": "failed", "summary": "", "source_note": "", "error": "diandian_compose_failed"}

        await source._sleeper(0.5)
        after_compose = await source._dump_ui(serial)
        latest_snap = after_compose
        guard = source._guard_snapshot(after_compose)
        if guard:
            return {"status": "failed", "summary": "", "source_note": "", "error": guard, "guard": guard}
        send_box = find_diandian_send_button(after_compose, find_diandian_editor(after_compose) or editor_box)
        if not send_box:
            return {"status": "failed", "summary": "", "source_note": "", "error": "diandian_send_button_not_found"}

        tap_send = await source._run_device(serial, "shell", "input", "tap", *_center(send_box))
        if tap_send is None or tap_send.returncode != 0:
            return {"status": "failed", "summary": "", "source_note": "", "error": "tap_diandian_send_failed"}

        polls = max(2, int(round(max_wait_seconds / 1.2)))
        prev_text = ""
        stable_hits = 0
        final_text = ""
        for _ in range(polls):
            await source._sleeper(1.2)
            poll_snap = await source._dump_ui(serial)
            latest_snap = poll_snap
            guard = source._guard_snapshot(poll_snap)
            if guard:
                return {"status": "failed", "summary": "", "source_note": "", "error": guard, "guard": guard}
            extracted = extract_diandian_reply(poll_snap, DIANDIAN_PROMPT)
            complete = is_diandian_reply_complete(poll_snap)
            if complete and extracted:
                final_text = extracted
                if extracted == prev_text:
                    stable_hits += 1
                    if stable_hits >= 1:
                        break
                else:
                    stable_hits = 0
            elif extracted:
                final_text = extracted
            prev_text = extracted

        if not final_text:
            return {"status": "failed", "summary": "", "source_note": "", "error": "diandian_reply_empty"}
        return {
            "status": "ok",
            "summary": final_text,
            "source_note": DIANDIAN_SOURCE_TAG,
            "error": "",
        }
    finally:
        if overlay_opened or is_diandian_overlay(latest_snap) or has_any_editor(latest_snap):
            await _dismiss_diandian_overlay(source, serial, latest_snap)
