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

_DAY_END_TASK_IDS = frozenset({
    "daily_aggregation",
    "diary_backfill",
    "diary_generation",
    "social_feed_summary",
    "unified_analysis",
    "memory_v2_online_ingest",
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
        from silicon_perception.collection.input_idle import get_system_input_idle_seconds

        sys_idle = get_system_input_idle_seconds()
        if isinstance(sys_idle, (int, float)):
            candidates.append(float(sys_idle))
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


def _active_chat_or_background_jobs_status() -> tuple[Optional[str], bool]:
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
            exempt = any(str(k) in _DAY_END_TASK_IDS for k, _ in active_items)
            return f"active_background_tasks:{','.join(labels)}", exempt
    except Exception:
        pass

    try:
        from shared_state import get_last_private_chat_time

        last_chat = get_last_private_chat_time(resolve_from_store=False)
        if last_chat is not None:
            local_last = last_chat.astimezone().replace(tzinfo=None) if last_chat.tzinfo else last_chat
            age = (datetime.now() - local_last).total_seconds()
            if 0 <= age < 120:
                return f"recent_private_chat:{int(age)}s", False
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
                    return f"active_wander_run:{run_id}", False
    except Exception:
        pass

    return None, False


def _has_active_chat_or_background_jobs() -> Optional[str]:
    reason, _ = _active_chat_or_background_jobs_status()
    return reason


def arm_resume_input_debounce(
    suppress_seconds: float = 30.0,
    rollback_seconds: float = 35.0,
) -> None:
    """Suppress wake-time USB/HID re-enumeration glitches while allowing genuine human input."""
    try:
        from silicon_perception.collection.raw_input_origin import get_input_origin_tracker

        get_input_origin_tracker().mark_unattended_power_resume(
            suppress_seconds=suppress_seconds,
            rollback_seconds=rollback_seconds,
        )
    except Exception:
        logger.debug("arm_resume_input_debounce skipped", exc_info=True)


def check_sleep_safety(
    policy: PowerPolicy,
    *,
    min_idle_seconds: Optional[int] = None,
    require_known_idle: bool = False,
) -> SafetyCheckResult:
    """Deterministic pre-sleep / pre-reboot safety check."""
    required_idle = (
        policy.safety_idle_seconds
        if min_idle_seconds is None
        else max(int(min_idle_seconds), int(policy.safety_idle_seconds))
    )
    idle_sec = current_input_idle_seconds()
    if idle_sec is None:
        if require_known_idle:
            return SafetyCheckResult(
                allowed=False,
                reason="user_input_idle_unknown",
                retry_after_seconds=60,
            )
    elif idle_sec < required_idle:
        return SafetyCheckResult(
            allowed=False,
            reason=f"user_input_active(idle={int(idle_sec)}s<{required_idle}s)",
            retry_after_seconds=60,
        )

    busy_reason, busy_exempt = _active_chat_or_background_jobs_status()
    if busy_reason:
        return SafetyCheckResult(
            allowed=False,
            reason=busy_reason,
            retry_after_seconds=60,
            exempt_max_defer=busy_exempt,
        )

    try:
        from auto_sleep_day_end import sleep_guard_status

        day_end_guard = sleep_guard_status()
        if day_end_guard:
            reason, exempt = day_end_guard
            return SafetyCheckResult(
                allowed=False,
                reason=reason,
                retry_after_seconds=60,
                exempt_max_defer=bool(exempt),
            )
    except Exception:
        pass

    return SafetyCheckResult(allowed=True)


def check_idle_reboot_safety(policy: PowerPolicy) -> SafetyCheckResult:
    """Conservative idle guard for overdue periodic reboot inside managed windows."""
    required_idle = max(1200, int(getattr(policy, "overdue_reboot_idle_seconds", 1200)))
    return check_sleep_safety(policy, min_idle_seconds=required_idle, require_known_idle=True)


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
    arm_resume_input_debounce(suppress_seconds=30.0, rollback_seconds=35.0)
    deadline = asyncio.get_running_loop().time() + max(1.0, float(timeout_seconds))
    # Always give OS NIC/Tailscale a short breathing pause after wake.
    await asyncio.sleep(3.0)
    while asyncio.get_running_loop().time() < deadline:
        try:
            import socket

            socket.getaddrinfo("localhost", None)
            return True
        except OSError:
            await asyncio.sleep(1.5)
    return False
