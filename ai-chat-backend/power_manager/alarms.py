"""Bridge active task_scheduler alarms and reminders into ExternalAlarm facts."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Iterable, Optional

from windows_power_mcp.models import ExternalAlarm

logger = logging.getLogger(__name__)


def _parse_local_datetime(raw: str) -> Optional[datetime]:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone().replace(tzinfo=None)
    return dt


def collect_upcoming_alarms(
    tasks: Optional[Iterable[object]] = None,
    *,
    now: Optional[datetime] = None,
    horizon_hours: int = 24,
) -> list[ExternalAlarm]:
    """Read upcoming active schedules/alarms within ``horizon_hours`` from ``now``."""
    anchor = (now or datetime.now()).replace(microsecond=0)
    horizon = anchor + timedelta(hours=max(1, int(horizon_hours)))

    if tasks is None:
        try:
            from task_scheduler import database as task_db

            tasks = task_db.list_tasks(include_inactive=False)
        except Exception:
            logger.debug("Unable to read task_scheduler tasks", exc_info=True)
            return []

    try:
        from task_scheduler.database import next_cron_occurrence
    except Exception:
        next_cron_occurrence = None

    results: list[ExternalAlarm] = []
    for task in tasks or ():
        if not getattr(task, "is_active", True):
            continue
        trigger_type = str(getattr(task, "trigger_type", "") or "").strip()
        cfg = getattr(task, "trigger_config", {}) or {}
        trigger_dt: Optional[datetime] = None

        if trigger_type == "datetime":
            at = _parse_local_datetime(cfg.get("datetime", ""))
            last = _parse_local_datetime(getattr(task, "last_triggered_at", "") or "")
            if at and at > anchor and (last is None or last < at):
                trigger_dt = at
        elif trigger_type == "cron" and next_cron_occurrence is not None:
            parts = str(cfg.get("cron") or "").strip().split()
            if len(parts) >= 5:
                cursor = anchor
                skip_key = str(getattr(task, "skip_occurrence", "") or "").strip()
                for _ in range(3):
                    try:
                        nxt = next_cron_occurrence(parts, cursor)
                    except (TypeError, ValueError):
                        nxt = None
                    if nxt is None:
                        break
                    if skip_key and nxt.strftime("%Y-%m-%dT%H:%M") == skip_key:
                        cursor = nxt + timedelta(minutes=1)
                        continue
                    trigger_dt = nxt
                    break

        if trigger_dt is None or not (anchor < trigger_dt <= horizon):
            continue

        task_type = str(getattr(task, "task_type", "reminder") or "reminder")
        alarm_enabled = bool(getattr(task, "alarm_enabled", False))
        kind = "alarm" if alarm_enabled else task_type
        results.append(
            ExternalAlarm(
                alarm_id=str(getattr(task, "id", "")),
                title=str(getattr(task, "title", "") or "定时任务"),
                trigger_at=trigger_dt.replace(microsecond=0).isoformat(timespec="seconds"),
                kind=kind,
                hard_alarm=alarm_enabled or task_type in {"reminder", "self_task", "inconsistency"},
            )
        )

    results.sort(key=lambda item: item.trigger_at)
    return results


def format_upcoming_alarms_fact(alarms: list[ExternalAlarm]) -> str:
    if not alarms:
        return "未来 24 小时内没有活跃闹钟或定时任务。"
    lines = ["未来 24 小时待触发闹钟与任务（如跨过其中任一项，系统将提前叫醒电脑）："]
    for item in alarms[:12]:
        tag = "手机原生闹钟" if item.kind == "alarm" else item.kind
        lines.append(f"- {item.trigger_at}｜{item.title}（{tag}，编号：{item.alarm_id}）")
    return "\n".join(lines)
