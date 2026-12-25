"""Singleton lifecycle and Wander/Sentinel coordination for MIRROW power management."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from windows_power_mcp.service import PowerManagementService
from windows_power_mcp.store import PowerStore
from windows_power_mcp.win_backend import SystemPowerBackend
from windows_power_mcp.window_math import resolve_window

from .alarms import collect_upcoming_alarms
from .guards import (
    arm_resume_input_debounce,
    check_idle_reboot_safety,
    check_sleep_safety,
    pre_sleep_flush,
    wait_network_ready,
)
from .sentinel_integration import dispatch_wake_to_sentinel

logger = logging.getLogger(__name__)

_service: Optional[PowerManagementService] = None
_power_driver_tasks: dict[str, asyncio.Task[Any]] = {}


async def _drive_standalone_power_run(runner: Any, run_id: str) -> None:
    try:
        for _ in range(8):
            res = await runner.tick(only_run_id=run_id)
            run = runner.store.get_run(run_id)
            if res.action == "invitation_finished" or not run or run.get("state") in {"completed", "interrupted", "aborted"}:
                return
            await asyncio.sleep(min(max(float(res.delay_seconds or 0.5), 0.1), 5.0))
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Standalone power schedule run failed: run_id=%s", run_id)
    finally:
        _power_driver_tasks.pop(run_id, None)


def _default_db_path() -> Path:
    return Path(__file__).resolve().parents[1] / "data" / "power_management.db"


def get_power_manager() -> Optional[PowerManagementService]:
    return _service


def is_wander_power_option_available() -> bool:
    """True only when autonomous power management is enabled AND inside the managed window."""
    svc = _service
    if svc is None:
        return False
    try:
        policy = svc.get_policy()
        if not policy.enabled:
            return False
        in_window, _, _, _ = resolve_window(svc.clock(), policy.window_start, policy.window_end)
        return in_window
    except Exception:
        return False


def power_opportunity_fact() -> Optional[dict[str, Any]]:
    """Return a concise objective status dict for Wander planning when active."""
    svc = _service
    if svc is None:
        return None
    try:
        policy = svc.get_policy()
        if not policy.enabled:
            return None
        now = svc.clock()
        in_window, window_key, _, win_end = resolve_window(now, policy.window_start, policy.window_end)
        plan = svc.store.get_active_plan()
        if not in_window and plan is None:
            return None
        return {
            "开启状态": True,
            "在托管时段内": in_window,
            "托管窗口": f"{policy.window_start}~{policy.window_end}",
            "当前窗口结束": win_end.isoformat(timespec="seconds"),
            "当前计划": (
                {
                    "状态": plan.status,
                    "睡眠时间": plan.sleep_at,
                    "设定起床": plan.requested_wake_at or "未设置",
                    "实际唤醒": plan.effective_wake_at or "未设置",
                }
                if plan
                else "尚未设置"
            ),
        }
    except Exception:
        return None


async def _on_enter_window(window_key: str, win_start: datetime, win_end: datetime) -> dict[str, Any]:
    """Activate Wander POWER_SCHEDULE immediately if idle, or right after current activity settles."""
    try:
        from shared_state import get_wander_manager

        wm = get_wander_manager()
        creator = getattr(wm, "_wander_creator", None) if wm else None
        if creator is None:
            return {"accepted": False, "reason": "wander_creator_unavailable"}
        runner = creator._ensure_runtime_runner()
        runner.initialize()
        result = await runner.request_power_schedule_activation(window_key)
        if result.get("status") == "queued_after_active_activity":
            return {"accepted": True, **result}
        if result.get("status") == "activated_now":
            run_id = str(result.get("run_id") or "")
            if run_id and not getattr(creator, "is_running", False):
                existing = _power_driver_tasks.get(run_id)
                if existing is None or existing.done():
                    _power_driver_tasks[run_id] = asyncio.create_task(
                        _drive_standalone_power_run(runner, run_id),
                        name=f"PowerScheduleRun:{run_id}",
                    )
            return {"accepted": True, **result}
        if result.get("status") == "already_active":
            return {"accepted": True, **result}
        return {"accepted": False, **result}
    except Exception as exc:
        logger.warning("Failed to activate Wander power schedule on window entry: %s", exc, exc_info=True)
        return {"accepted": False, "reason": type(exc).__name__}


async def start_power_manager(
    *,
    db_path: Optional[Path] = None,
    backend: Optional[SystemPowerBackend] = None,
    enable_wake_monitor: bool = True,
) -> PowerManagementService:
    global _service
    if _service is not None:
        return _service
    store = PowerStore(db_path or _default_db_path())
    store.initialize()
    svc = PowerManagementService(
        store,
        backend=backend,
        external_alarms_provider=collect_upcoming_alarms,
        busy_guard_provider=check_sleep_safety,
        idle_reboot_guard_provider=check_idle_reboot_safety,
        pre_sleep_hook=pre_sleep_flush,
        on_wake_event=dispatch_wake_to_sentinel,
        on_resume_detected_hook=arm_resume_input_debounce,
        on_enter_window=_on_enter_window,
        wait_network_ready=wait_network_ready,
        enable_wake_monitor=enable_wake_monitor,
    )
    _service = svc
    await svc.start()
    return svc


async def stop_power_manager() -> None:
    global _service
    for task in list(_power_driver_tasks.values()):
        if not task.done():
            task.cancel()
    _power_driver_tasks.clear()
    if _service is not None:
        await _service.stop()
        _service = None
