"""隐形 Open Loop 副信道：从所有表达与结算出口低成本更新此刻挂念。"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

OPEN = "⟦MIRROW:OPEN_LOOP⟧"
CLOSE = "⟦/MIRROW:OPEN_LOOP⟧"

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_VALID_ACTIONS = {"hold", "revise", "release", "reinforce", "snooze"}
_MAX_UPDATES = 4
_MAX_HOLDS = 2

OPEN_LOOP_SIDECAR_INSTRUCTION = (
    "\n如果本轮涉及彼此许诺与约定、待等结果、牵挂近况，或已有挂念需要改写/强化/暂放/放下，"
    "可在回复末尾附隐形标记（无变化不用附）：\n"
    '⟦MIRROW:OPEN_LOOP⟧[{"action":"hold|revise|release|reinforce|snooze",'
    '"target":"已有原话(hold不填)","content":"具体的话(带明确月日/状态)",'
    '"wake_at":"snooze用ISO时间","reason":"简短缘由"}]⟦/MIRROW:OPEN_LOOP⟧\n'
    "同一件事直接revise，已了结及时release；hold/revise带明确月日或状态，target填原话。标有「隐约有点快忘了」仍挂心可用reinforce留住，否则本轮后自然淡出；只写真实变化。"
)

WANDER_OPEN_LOOP_INSTRUCTION = (
    '可选字段 "open_loop_updates"（没有变化时填 [] 或省略）：'
    '每项 {"action":"hold|revise|release|reinforce|snooze","target":"已有条目原话(hold不填)",'
    '"content":"具体明确的话(带上明确月日或客观状态)","wake_at":"snooze用ISO时间","reason":"简短缘由"}；'
    "可用于记下新形成的许诺约定、待等结果或牵挂，以及改写、强化、暂放或放下已有条目；"
    "同一件事已有条目直接revise，已办妥或确认平安及时release，未变化条目保持不动。"
)


@dataclass(frozen=True)
class OpenLoopSidecarResult:
    clean_content: str
    updates: List[Dict[str, Any]]
    had_sidecar: bool
    valid: bool


def _bounded_text(value: Any, limit: int = 180) -> str:
    text = " ".join(str(value or "").split()).strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip()


def _normalize_future_shanghai_iso(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    candidate = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        dt = datetime.fromisoformat(candidate)
    except ValueError:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_SHANGHAI_TZ)
    else:
        dt = dt.astimezone(_SHANGHAI_TZ)
    if dt <= datetime.now(_SHANGHAI_TZ):
        return ""
    return dt.isoformat(timespec="seconds")


def normalize_open_loop_updates(raw_updates: Any) -> List[Dict[str, Any]]:
    """校验并规整来自副信道或 JSON 字段的 open_loop_updates。"""
    if isinstance(raw_updates, dict):
        if "updates" in raw_updates:
            raw_updates = raw_updates.get("updates")
        elif "open_loop_updates" in raw_updates:
            raw_updates = raw_updates.get("open_loop_updates")
        elif "action" in raw_updates:
            raw_updates = [raw_updates]
    if not isinstance(raw_updates, list):
        return []

    normalized: List[Dict[str, Any]] = []
    hold_count = 0
    for item in raw_updates:
        if not isinstance(item, dict):
            continue
        action = str(item.get("action") or "").strip().lower()
        if action not in _VALID_ACTIONS:
            continue

        from .manager import strip_display_suffixes

        target = _bounded_text(item.get("target") or item.get("ref") or item.get("loop_id"), 180)
        content = _bounded_text(strip_display_suffixes(str(item.get("content") or "")), 180)
        reason = _bounded_text(item.get("reason"), 160)

        if action == "hold":
            if not content or hold_count >= _MAX_HOLDS:
                continue
            hold_count += 1
            entry = {
                "action": action,
                "target": "",
                "content": content,
                "wake_at": "",
                "reason": reason,
            }
        elif action == "revise":
            if not target or not content:
                continue
            entry = {
                "action": action,
                "target": target,
                "content": content,
                "wake_at": "",
                "reason": reason,
            }
        elif action in {"release", "reinforce"}:
            if not target:
                continue
            entry = {
                "action": action,
                "target": target,
                "content": "",
                "wake_at": "",
                "reason": reason,
            }
        else:  # snooze
            wake_at = _normalize_future_shanghai_iso(item.get("wake_at"))
            if not target or not wake_at:
                continue
            entry = {
                "action": action,
                "target": target,
                "content": "",
                "wake_at": wake_at,
                "reason": reason,
            }

        normalized.append(entry)
        if len(normalized) >= _MAX_UPDATES:
            break
    return normalized


def _unwrap_fence(text: str) -> str:
    cleaned = str(text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    return cleaned


def _parse_json_payload(inner: str) -> Tuple[Optional[List[Dict[str, Any]]], bool]:
    cleaned = _unwrap_fence(inner)
    if not cleaned:
        return None, False
    try:
        parsed = json.loads(cleaned)
    except (TypeError, ValueError):
        return None, False

    if isinstance(parsed, dict):
        if "updates" in parsed:
            raw_list = parsed.get("updates")
        elif "open_loop_updates" in parsed:
            raw_list = parsed.get("open_loop_updates")
        elif "action" in parsed:
            raw_list = [parsed]
        else:
            return None, False
        if not isinstance(raw_list, list):
            return None, False
    elif isinstance(parsed, list):
        raw_list = parsed
    else:
        return None, False

    return normalize_open_loop_updates(raw_list), True


def parse_open_loop_sidecar(text: Any) -> OpenLoopSidecarResult:
    """无条件剥离回复中的 Open Loop 隐形标记，并尽量解析其中合法更新。"""
    raw = "" if text is None else str(text)
    if OPEN not in raw and CLOSE not in raw:
        return OpenLoopSidecarResult(clean_content=raw, updates=[], had_sidecar=False, valid=False)

    parts: List[str] = []
    collected: List[Dict[str, Any]] = []
    had_sidecar = False
    has_valid = False
    pos = 0
    total = len(raw)

    while pos < total:
        start = raw.find(OPEN, pos)
        if start == -1:
            parts.append(raw[pos:])
            break
        parts.append(raw[pos:start])
        had_sidecar = True
        inner_start = start + len(OPEN)
        end = raw.find(CLOSE, inner_start)
        if end == -1:
            # 丢弃未闭合尾巴，防止任何残片漏出可见回复。
            break
        block_updates, block_valid = _parse_json_payload(raw[inner_start:end])
        if block_valid and block_updates is not None:
            has_valid = True
            collected.extend(block_updates)
        pos = end + len(CLOSE)

    stitched = "".join(parts)
    if CLOSE in stitched:
        had_sidecar = True
        stitched = stitched.replace(CLOSE, "")
    clean = re.sub(r"\n{3,}", "\n\n", stitched).strip()
    updates = normalize_open_loop_updates(collected) if has_valid else []
    return OpenLoopSidecarResult(
        clean_content=clean,
        updates=updates,
        had_sidecar=had_sidecar,
        valid=has_valid,
    )


def strip_open_loop_sidecar(text: Any) -> str:
    return parse_open_loop_sidecar(text).clean_content


def apply_open_loop_updates(
    updates: Any,
    *,
    source: str,
    store: Any = None,
) -> List[Dict[str, Any]]:
    """逐项安全落库 open_loop_updates；单项失败不连累同轮其他操作或主链路。"""
    items = normalize_open_loop_updates(updates)
    if not items:
        return []

    from .manager import get_open_loop_store, normalize_loop_reference

    target_store = store or get_open_loop_store()
    source_tag = _bounded_text(source or "unknown", 48) or "unknown"

    existing_norms = set()
    try:
        for row in target_store.list_for_context():
            if row.get("status") in {"active", "snoozed"}:
                norm = normalize_loop_reference(row.get("content", ""))
                if norm:
                    existing_norms.add(norm)
    except Exception:
        existing_norms = set()

    applied: List[Dict[str, Any]] = []
    for item in items:
        action = item["action"]
        audit_reason = f"sidecar:{source_tag}" + (f" | {item['reason']}" if item["reason"] else "")
        try:
            updated_row: Optional[Dict[str, Any]] = None
            if action == "hold":
                norm = normalize_loop_reference(item["content"])
                if norm and norm in existing_norms:
                    continue
                updated_row = target_store.hold(item["content"], reason=audit_reason)
                if updated_row and norm:
                    existing_norms.add(norm)
            elif action == "revise":
                loop_id = target_store.resolve_reference(item["target"])
                updated_row = target_store.revise(loop_id, item["content"], reason=audit_reason)
                if updated_row:
                    old_norm = normalize_loop_reference(item["target"])
                    new_norm = normalize_loop_reference(item["content"])
                    if old_norm and old_norm != new_norm:
                        existing_norms.discard(old_norm)
                    if new_norm:
                        existing_norms.add(new_norm)
            elif action == "release":
                loop_id = target_store.resolve_reference(item["target"])
                updated_row = target_store.release(loop_id, reason=audit_reason)
                if updated_row:
                    existing_norms.discard(normalize_loop_reference(updated_row.get("content", "")))
            elif action == "reinforce":
                loop_id = target_store.resolve_reference(item["target"])
                updated_row = target_store.reinforce(loop_id, reason=audit_reason)
            elif action == "snooze":
                loop_id = target_store.resolve_reference(item["target"])
                updated_row = target_store.snooze(loop_id, item["wake_at"], reason=audit_reason)
            if updated_row:
                applied.append(
                    {
                        "action": action,
                        "id": str(updated_row.get("id") or ""),
                        "content": str(updated_row.get("content") or ""),
                        "status": str(updated_row.get("status") or ""),
                    }
                )
        except Exception:
            logger.debug("open loop sidecar item skipped (%s/%s)", source_tag, action, exc_info=True)
    return applied
