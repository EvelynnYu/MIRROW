"""FastAPI endpoints for the independent Power Management settings page."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .bridge import get_power_manager

router = APIRouter(prefix="/api/power-management", tags=["power-management"])


class PolicyUpdateBody(BaseModel):
    enabled: Optional[bool] = None
    window_start: Optional[str] = None
    window_end: Optional[str] = None
    sleep_mode: Optional[str] = None
    alarm_lead_minutes: Optional[int] = None
    periodic_reboot_enabled: Optional[bool] = None
    periodic_reboot_days: Optional[int] = None
    safety_idle_seconds: Optional[int] = None
    default_sleep_time: Optional[str] = None
    default_wake_time: Optional[str] = None


class ScheduleCreateBody(BaseModel):
    sleep_at: str
    wake_at: Optional[str] = None
    note: str = ""
    source: str = "manual_ui"


def _require_service():
    svc = get_power_manager()
    if svc is None:
        raise HTTPException(status_code=503, detail="电源托管服务尚未启动")
    return svc


@router.get("/status")
async def get_power_status() -> dict[str, Any]:
    svc = _require_service()
    status = await svc.get_status()
    status["readiness"] = svc.inspect_readiness()
    return status


@router.put("/policy")
async def update_power_policy(body: PolicyUpdateBody) -> dict[str, Any]:
    svc = _require_service()
    try:
        saved = svc.update_policy(body.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await svc.ensure_default_schedule()
    return {"ok": True, "policy": saved.to_dict()}


@router.post("/schedule")
async def set_power_schedule(body: ScheduleCreateBody) -> dict[str, Any]:
    svc = _require_service()
    result = await svc.set_schedule(
        body.sleep_at,
        body.wake_at,
        note=body.note,
        source=body.source,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message") or result.get("error") or "无法登记计划")
    return result


@router.delete("/schedule")
async def cancel_power_schedule(reason: str = "cancelled_from_ui") -> dict[str, Any]:
    svc = _require_service()
    return await svc.cancel_schedule(reason=reason)


@router.get("/history")
async def get_sleep_history(limit: int = 30) -> dict[str, Any]:
    svc = _require_service()
    return {"items": svc.get_history(limit=limit)}


@router.post("/trigger-plan")
async def trigger_power_plan_now() -> dict[str, Any]:
    svc = _require_service()
    status = await svc.get_status()
    if not (status.get("policy") or {}).get("enabled"):
        raise HTTPException(status_code=400, detail="请先开启自主电源托管")
    if not status.get("in_managed_window"):
        raise HTTPException(status_code=400, detail="当前不在设定的托管时间段内")
    from .bridge import _on_enter_window
    from windows_power_mcp.window_math import parse_dt

    return await _on_enter_window(
        status["window_key"],
        parse_dt(status["window_start"]),
        parse_dt(status["window_end"]),
    )
