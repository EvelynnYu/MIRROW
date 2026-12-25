"""Data models for standalone Windows autonomous power management."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Optional


class SleepMode(str, Enum):
    SLEEP = "sleep"
    HIBERNATE = "hibernate"


class PlanStatus(str, Enum):
    SCHEDULED = "scheduled"
    SLEEPING = "sleeping"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    DECLINED = "declined"


class WakeReason(str, Enum):
    SCHEDULED = "scheduled"
    ALARM_EARLY_WAKE = "alarm_early_wake"
    MANUAL_EARLY_WAKE = "manual_early_wake"
    MANUAL_NO_WAKE_TIME = "manual_no_wake_time"
    SPURIOUS_HARDWARE_WAKE = "spurious_hardware_wake"
    OVERDUE_IDLE_REBOOT = "overdue_idle_reboot"
    UNEXPECTED_RESUME = "unexpected_resume"


@dataclass
class PowerPolicy:
    enabled: bool = False
    window_start: str = "01:00"
    window_end: str = "09:00"
    sleep_mode: str = SleepMode.SLEEP.value
    alarm_lead_minutes: int = 5
    periodic_reboot_enabled: bool = True
    periodic_reboot_days: int = 5
    overdue_reboot_idle_seconds: int = 1200
    last_real_reboot_at: Optional[str] = None
    safety_idle_seconds: int = 180
    wake_grace_minutes: int = 2
    wake_task_name: str = "WindowsPowerMCP_WakeTimer"
    max_defer_minutes: int = 45
    default_sleep_time: Optional[str] = None
    default_wake_time: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "PowerPolicy":
        if not isinstance(data, dict):
            return cls()
        defaults = cls()

        def _clean_opt_time(val: Any) -> Optional[str]:
            text = str(val).strip() if val is not None else ""
            return text or None

        sleep_mode = str(data.get("sleep_mode") or defaults.sleep_mode).strip().lower()
        if sleep_mode not in {SleepMode.SLEEP.value, SleepMode.HIBERNATE.value}:
            sleep_mode = defaults.sleep_mode
        return cls(
            enabled=bool(data.get("enabled", defaults.enabled)),
            window_start=str(data.get("window_start") or defaults.window_start).strip(),
            window_end=str(data.get("window_end") or defaults.window_end).strip(),
            sleep_mode=sleep_mode,
            alarm_lead_minutes=max(0, min(60, int(data.get("alarm_lead_minutes", defaults.alarm_lead_minutes)))),
            periodic_reboot_enabled=bool(data.get("periodic_reboot_enabled", defaults.periodic_reboot_enabled)),
            periodic_reboot_days=max(1, min(90, int(data.get("periodic_reboot_days", defaults.periodic_reboot_days)))),
            overdue_reboot_idle_seconds=max(
                300,
                min(7200, int(data.get("overdue_reboot_idle_seconds", defaults.overdue_reboot_idle_seconds))),
            ),
            last_real_reboot_at=(str(data["last_real_reboot_at"]).strip() if data.get("last_real_reboot_at") else None),
            safety_idle_seconds=max(0, min(3600, int(data.get("safety_idle_seconds", defaults.safety_idle_seconds)))),
            wake_grace_minutes=max(0, min(30, int(data.get("wake_grace_minutes", defaults.wake_grace_minutes)))),
            wake_task_name=str(data.get("wake_task_name") or defaults.wake_task_name).strip() or defaults.wake_task_name,
            max_defer_minutes=max(5, min(240, int(data.get("max_defer_minutes", defaults.max_defer_minutes)))),
            default_sleep_time=_clean_opt_time(data.get("default_sleep_time", defaults.default_sleep_time)),
            default_wake_time=_clean_opt_time(data.get("default_wake_time", defaults.default_wake_time)),
        )


@dataclass(frozen=True)
class ExternalAlarm:
    alarm_id: str
    title: str
    trigger_at: str
    kind: str = "alarm"
    hard_alarm: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PowerPlan:
    plan_id: str
    window_key: str
    status: str
    sleep_at: str
    requested_wake_at: Optional[str] = None
    effective_wake_at: Optional[str] = None
    wake_override_reason: str = ""
    wake_override_alarm_id: str = ""
    wake_override_alarm_title: str = ""
    wake_override_alarm_at: Optional[str] = None
    note: str = ""
    source: str = "agent"
    defer_reason: str = ""
    deferred_until: Optional[str] = None
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SleepSessionRecord:
    session_id: str
    plan_id: str
    window_key: str
    sleep_mode: str
    slept_at: str
    requested_wake_at: Optional[str] = None
    effective_wake_at: Optional[str] = None
    actual_woke_at: Optional[str] = None
    wake_reason: str = WakeReason.UNEXPECTED_RESUME.value
    wake_detail: str = ""
    alarm_id: str = ""
    alarm_title: str = ""
    alarm_at: Optional[str] = None
    notified: bool = False
    reboot_triggered: bool = False
    in_managed_window_on_wake: bool = False
    created_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class WakeEvent:
    session: SleepSessionRecord
    plan: Optional[PowerPlan]
    wake_reason: str
    in_managed_window: bool
    next_window_end: Optional[str] = None
    upcoming_alarms: list[ExternalAlarm] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "session": self.session.to_dict(),
            "plan": self.plan.to_dict() if self.plan else None,
            "wake_reason": self.wake_reason,
            "in_managed_window": self.in_managed_window,
            "next_window_end": self.next_window_end,
            "upcoming_alarms": [item.to_dict() for item in self.upcoming_alarms],
        }


@dataclass(frozen=True)
class SafetyCheckResult:
    allowed: bool
    reason: str = ""
    retry_after_seconds: int = 60
    exempt_max_defer: bool = False
