"""Safety guards, pre-sleep flush, and post-resume network readiness checks."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Optional

from windows_power_mcp.models import PowerPolicy, SafetyCheckResult

logger = logging.getLogger(__name__)

_TERMINAL_TASK_STATUSES = frozenset({
    "completed",
    "error",
    "failed",
    "cancelled",
    "canceled",
    "cached",
    "skipped",
    "done",
})


def current_input_idle_seconds() -> Optional[float]:
    """Read local physical, remote HID, and system-level idle seconds."""
    candidates = []
    try:
        from silicon_perception.collection.raw_input_origin import get_input_origin_tracker

        state = get_input_origin_tracker().snapshot()
        candidates.extend(
            float(val)
            for val in (state.physical_input_idle, state.remote_input_idle)
            if isinstance(val, (int, float))
        )
    except Exception:
        pass
    try:
        from silicon_perception.collection import input_idle as input_idle_mod

        fn = getattr(input_idle_mod, "get_system_input_idle_seconds", None)
        if callable(fn):
            sys_idle = fn()
            if isinstance(sys_idle, (int, float)):
                candidates.append(float(sys_idle))
    except Exception:
        pass
    try:
        from windows_power_mcp.win_backend import windows_idle_seconds

        win_idle = windows_idle_seconds()
        if isinstance(win_idle, (int, float)):
            candidates.append(float(win_idle))
    except Exception:
        pass
    if candidates:
        return float(min(candidates))
    try:
        from silicon_perception import get_sentinel

        sentinel = get_sentinel()
        snap = getattr(sentinel, "_last_snapshot", None) if sentinel else None
        if snap is not None:
            snap_candidates = [
                float(val)
                for val in (
                    getattr(snap, "input_idle_seconds", None),
                    getattr(snap, "remote_input_idle_seconds", None),
                    getattr(snap, "system_input_idle_seconds", None),
                )
                if isinstance(val, (int, float))
            ]
            if snap_candidates:
                return float(min(snap_candidates))
    except Exception:
        pass
    return None


def _has_active_chat_or_background_jobs() -> Optional[str]:
    try:
        from shared_state import get_pending_tasks

        pending = get_pending_tasks() or {}
        active_items = [
            (k, v)
            for k, v in pending.items()
            if not (
                isinstance(v, dict)
                and str(v.get("status") or "").strip().lower() in _TERMINAL_TASK_STATUSES
            )
        ]
        if active_items:
            labels = [
                str(v.get("label") or k) if isinstance(v, dict) else str(k)
                for k, v in active_items[:3]
            ]
            return f"active_background_tasks:{','.join(labels)}"
    except Exception:
        pass

    try:
        from shared_state import get_last_private_chat_time

        last_chat = get_last_private_chat_time(resolve_from_store=False)
        if last_chat is not None:
            local_last = last_chat.astimezone().replace(tzinfo=None) if last_chat.tzinfo else last_chat
            age = (datetime.now() - local_last).total_seconds()
            if 0 <= age < 120:
                return f"recent_private_chat:{int(age)}s"
    except Exception:
        pass

    try:
        from shared_state import get_wander_manager

        wm = get_wander_manager()
        creator = getattr(wm, "_wander_creator", None) if wm else None
        runner = getattr(creator, "_runtime_runner", None) if creator else None
        if runner is not None:
            active = runner.store.get_active_run()
            if active is not None:
                run_id = str(active.get("run_id") or "")
                activities = runner.store.list_activities(run_id)
                non_terminal = [
                    a
                    for a in activities
                    if str(a.get("state") or "") not in {"completed", "aborted", "interrupted"}
                ]
                if non_terminal and all(
                    str(a.get("activity_type") or "") == "sleep"
                    for a in non_terminal
                ):
                    pass
                else:
                    return f"active_wander_run:{run_id}"
    except Exception:
        pass

    return None


def check_sleep_safety(policy: PowerPolicy) -> SafetyCheckResult:
    """Deterministic pre-sleep safety check."""
    idle_sec = current_input_idle_seconds()
    if idle_sec is not None and idle_sec < policy.safety_idle_seconds:
        return SafetyCheckResult(
            allowed=False,
            reason=f"user_input_active(idle={int(idle_sec)}s<{policy.safety_idle_seconds}s)",
            retry_after_seconds=60,
        )

    busy_reason = _has_active_chat_or_background_jobs()
    if busy_reason:
        return SafetyCheckResult(
            allowed=False,
            reason=busy_reason,
            retry_after_seconds=60,
        )

    return SafetyCheckResult(allowed=True)


async def pre_sleep_flush() -> None:
    """Flush buffered session data and clear stale BLE handles before suspending."""
    try:
        from session_manager import get_global_session_manager

        mgr = get_global_session_manager()
        if mgr is not None:
            await asyncio.wait_for(mgr.flush_all_buffers(), timeout=4.0)
    except Exception:
        logger.debug("pre_sleep_flush session flush skipped", exc_info=True)

    try:
        from silicon_perception import get_sentinel

        sentinel = get_sentinel()
        hr_src = getattr(sentinel, "_hr_source", None) if sentinel else None
        if hr_src is not None and getattr(hr_src, "_client", None) is not None:
            hr_src._client = None
    except Exception:
        logger.debug("pre_sleep_flush BLE reset skipped", exc_info=True)


async def wait_network_ready(timeout_seconds: float = 20.0) -> bool:
    """Wait briefly after resume for local networking / DNS to settle."""
    deadline = asyncio.get_running_loop().time() + max(1.0, float(timeout_seconds))
    # Always give OS NIC/VPN a short breathing pause after wake.
    await asyncio.sleep(3.0)
    while asyncio.get_running_loop().time() < deadline:
        try:
            import socket

            socket.getaddrinfo("localhost", None)
            return True
        except OSError:
            await asyncio.sleep(1.5)
    return False
