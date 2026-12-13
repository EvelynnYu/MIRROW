"""Standalone Windows autonomous power management library and MCP server."""

from .models import (
    ExternalAlarm,
    PlanStatus,
    PowerPlan,
    PowerPolicy,
    SafetyCheckResult,
    SleepMode,
    SleepSessionRecord,
    WakeEvent,
    WakeReason,
)
from .service import PowerManagementService
from .store import PowerStore
from .win_backend import FakePowerBackend, SystemPowerBackend, WindowsPowerBackend

__all__ = [
    "ExternalAlarm",
    "FakePowerBackend",
    "PlanStatus",
    "PowerManagementService",
    "PowerPlan",
    "PowerPolicy",
    "PowerStore",
    "SafetyCheckResult",
    "SleepMode",
    "SleepSessionRecord",
    "SystemPowerBackend",
    "WakeEvent",
    "WakeReason",
    "WindowsPowerBackend",
]
