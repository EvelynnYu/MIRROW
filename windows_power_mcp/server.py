"""FastMCP server exposing autonomous Windows power management tools and resources."""

from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from mcp.server.fastmcp import FastMCP

from .models import PowerPolicy, SafetyCheckResult, SleepMode
from .service import PowerManagementService
from .store import PowerStore
from .win_backend import SystemPowerBackend, windows_idle_seconds


def default_db_path() -> Path:
    env_path = str(os.getenv("WINDOWS_POWER_MCP_DB", "") or "").strip()
    if env_path:
        return Path(env_path)
    return Path.cwd() / "data" / "power_management.db"


def _check_windows_idle(policy: PowerPolicy) -> SafetyCheckResult:
    if not policy.safety_idle_seconds:
        return SafetyCheckResult(allowed=True)
    idle = windows_idle_seconds()
    if idle < policy.safety_idle_seconds:
        return SafetyCheckResult(allowed=False, reason="recent_input", retry_after_seconds=30)
    return SafetyCheckResult(allowed=True)


def create_server(
    service: Optional[PowerManagementService] = None,
    *,
    db_path: str | Path | None = None,
    backend: Optional[SystemPowerBackend] = None,
) -> FastMCP:
    """Create a FastMCP server bound to a ``PowerManagementService`` instance."""
    if service is None:
        store = PowerStore(db_path or default_db_path())
        store.initialize()
        service = PowerManagementService(
            store, backend=backend, enable_wake_monitor=False,
            busy_guard_provider=_check_windows_idle if backend is None else None,
        )

    @asynccontextmanager
    async def lifespan(_server):
        owned = not service.running
        if owned:
            await service.start()
        try:
            yield service
        finally:
            if owned:
                await service.stop()

    mcp = FastMCP("windows-power-mcp", lifespan=lifespan)

    @mcp.tool(description="Get current autonomous power policy, managed window state, active schedule, upcoming alarms, and latest wake record.")
    async def get_power_status() -> dict[str, Any]:
        return await service.get_status()

    @mcp.tool(description="Set a sleep time and optional wake time (omit or pass null for manual wake). Applies external-alarm lead wake automatically.")
    async def set_power_schedule(
        sleep_at: str,
        wake_at: Optional[str] = None,
        note: str = "",
        source: str = "mcp",
    ) -> dict[str, Any]:
        return await service.set_schedule(sleep_at, wake_at, note=note, source=source)

    @mcp.tool(description="Cancel any active scheduled sleep/wake plan and remove pending Windows WakeToRun timer.")
    async def cancel_power_schedule(reason: str = "cancelled_by_mcp") -> dict[str, Any]:
        return await service.cancel_schedule(reason=reason)

    @mcp.tool(description="Decline sleeping during the current managed window so automatic window-entry prompts stop.")
    async def decline_window_sleep(reason: str = "declined") -> dict[str, Any]:
        return await service.decline_current_window(reason=reason)

    @mcp.tool(description="Return recent sleep and wake history records with planned vs. actual wake times and wake reasons.")
    async def get_sleep_history(limit: int = 30) -> list[dict[str, Any]]:
        return service.get_history(limit=limit)

    @mcp.tool(description="Update the power policy. For daily defaults use local HH:MM, an empty string to clear, or omit to keep.")
    async def update_power_policy(
        enabled: Optional[bool] = None,
        window_start: Optional[str] = None,
        window_end: Optional[str] = None,
        sleep_mode: Optional[str] = None,
        alarm_lead_minutes: Optional[int] = None,
        periodic_reboot_enabled: Optional[bool] = None,
        periodic_reboot_days: Optional[int] = None,
        safety_idle_seconds: Optional[int] = None,
        default_sleep_time: Optional[str] = None,
        default_wake_time: Optional[str] = None,
    ) -> dict[str, Any]:
        patch: dict[str, Any] = {}
        if enabled is not None:
            patch["enabled"] = enabled
        if window_start is not None:
            patch["window_start"] = window_start
        if window_end is not None:
            patch["window_end"] = window_end
        if sleep_mode is not None:
            if sleep_mode not in {SleepMode.SLEEP.value, SleepMode.HIBERNATE.value}:
                return {"ok": False, "error": "invalid_sleep_mode"}
            patch["sleep_mode"] = sleep_mode
        if alarm_lead_minutes is not None:
            patch["alarm_lead_minutes"] = alarm_lead_minutes
        if periodic_reboot_enabled is not None:
            patch["periodic_reboot_enabled"] = periodic_reboot_enabled
        if periodic_reboot_days is not None:
            patch["periodic_reboot_days"] = periodic_reboot_days
        if safety_idle_seconds is not None:
            patch["safety_idle_seconds"] = safety_idle_seconds
        if default_sleep_time is not None:
            patch["default_sleep_time"] = default_sleep_time
        if default_wake_time is not None:
            patch["default_wake_time"] = default_wake_time
        saved = service.update_policy(patch)
        result = await service.ensure_default_schedule()
        return {"ok": True, "policy": saved.to_dict(), "default_schedule": result}

    @mcp.tool(description="Run a read-only check of Windows S3/S4 support, RTC wake timer policy, hybrid sleep, and logon configuration.")
    async def inspect_windows_power_readiness() -> dict[str, Any]:
        return service.inspect_readiness()

    @mcp.resource("power://status", mime_type="application/json")
    async def status_resource() -> str:
        return json.dumps(await service.get_status(), ensure_ascii=False, indent=2)

    @mcp.resource("power://history", mime_type="application/json")
    async def history_resource() -> str:
        return json.dumps(service.get_history(limit=30), ensure_ascii=False, indent=2)

    return mcp
