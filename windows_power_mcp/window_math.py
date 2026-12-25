"""Pure time-window, alarm-override, and resume-classification math."""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta
from typing import Any, Optional, Sequence

from .models import ExternalAlarm, PowerPolicy, WakeReason

_HHMM_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def parse_dt(value: str | datetime) -> datetime:
    """Parse an ISO timestamp into a naive local datetime."""
    if isinstance(value, datetime):
        dt = value
    else:
        raw = str(value or "").strip()
        if not raw:
            raise ValueError("empty_datetime")
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if dt.tzinfo is not None:
        return dt.astimezone().replace(tzinfo=None)
    return dt


def parse_hhmm(value: str) -> tuple[int, int]:
    match = _HHMM_RE.match(str(value or "").strip())
    if not match:
        raise ValueError(f"invalid_hhmm: {value!r}")
    return int(match.group(1)), int(match.group(2))


def format_hhmm(value: str) -> str:
    h, m = parse_hhmm(value)
    return f"{h:02d}:{m:02d}"


def resolve_window(
    now: datetime,
    start_hhmm: str,
    end_hhmm: str,
) -> tuple[bool, str, datetime, datetime]:
    """Resolve whether ``now`` is inside ``[start, end)``, supporting cross-midnight windows.

    Returns ``(in_window, window_key, window_start_dt, window_end_dt)``.
    When outside the window, ``window_start_dt`` and ``window_end_dt`` identify
    the next upcoming window.
    """
    now_local = parse_dt(now)
    sh, sm = parse_hhmm(start_hhmm)
    eh, em = parse_hhmm(end_hhmm)
    start_t = time(sh, sm)
    end_t = time(eh, em)
    today = now_local.date()

    if start_t == end_t:
        raise ValueError("window_start and window_end must differ")

    if start_t < end_t:
        today_start = datetime.combine(today, start_t)
        today_end = datetime.combine(today, end_t)
        if today_start <= now_local < today_end:
            return True, today_start.strftime("%Y-%m-%dT%H:%M"), today_start, today_end
        if now_local < today_start:
            return False, today_start.strftime("%Y-%m-%dT%H:%M"), today_start, today_end
        next_start = today_start + timedelta(days=1)
        next_end = today_end + timedelta(days=1)
        return False, next_start.strftime("%Y-%m-%dT%H:%M"), next_start, next_end

    # Cross-midnight window: e.g. 23:00 -> 08:00
    prev_start = datetime.combine(today - timedelta(days=1), start_t)
    today_end = datetime.combine(today, end_t)
    if prev_start <= now_local < today_end:
        return True, prev_start.strftime("%Y-%m-%dT%H:%M"), prev_start, today_end

    today_start = datetime.combine(today, start_t)
    next_end = datetime.combine(today + timedelta(days=1), end_t)
    if today_start <= now_local < next_end:
        return True, today_start.strftime("%Y-%m-%dT%H:%M"), today_start, next_end

    return False, today_start.strftime("%Y-%m-%dT%H:%M"), today_start, next_end


def resolve_plan_datetimes(
    now: datetime,
    sleep_at_raw: str,
    wake_at_raw: Optional[str],
    *,
    max_sleep_hours: int = 24,
) -> tuple[datetime, Optional[datetime]]:
    """Normalize ``sleep_at`` and optional ``wake_at`` strings against ``now``."""
    now_local = parse_dt(now)
    sleep_text = str(sleep_at_raw or "").strip()
    if not sleep_text or sleep_text.lower() in {"now", "immediately", "立即", "现在"}:
        sleep_dt = now_local
    elif _HHMM_RE.match(sleep_text):
        sh, sm = parse_hhmm(sleep_text)
        candidate = datetime.combine(now_local.date(), time(sh, sm))
        if candidate < now_local - timedelta(hours=12):
            candidate += timedelta(days=1)
        if candidate < now_local - timedelta(minutes=2):
            raise ValueError("sleep_at_in_past")
        if candidate < now_local:
            candidate = now_local
        sleep_dt = candidate
    else:
        sleep_dt = parse_dt(sleep_text)
        if sleep_dt < now_local - timedelta(minutes=2):
            raise ValueError("sleep_at_in_past")
        if sleep_dt < now_local:
            sleep_dt = now_local

    if sleep_dt - now_local > timedelta(hours=24):
        raise ValueError("sleep_at_too_far_ahead")

    wake_text = str(wake_at_raw or "").strip() if wake_at_raw is not None else ""
    if not wake_text or wake_text.lower() in {"none", "null", "manual", "不设", "手动"}:
        return sleep_dt.replace(microsecond=0), None

    if _HHMM_RE.match(wake_text):
        wh, wm = parse_hhmm(wake_text)
        wake_dt = datetime.combine(sleep_dt.date(), time(wh, wm))
        if wake_dt <= sleep_dt:
            wake_dt += timedelta(days=1)
    else:
        wake_dt = parse_dt(wake_text)

    if wake_dt <= sleep_dt:
        raise ValueError("wake_at_not_after_sleep_at")
    if wake_dt - sleep_dt > timedelta(hours=max_sleep_hours):
        raise ValueError("sleep_duration_exceeds_limit")
    return sleep_dt.replace(microsecond=0), wake_dt.replace(microsecond=0)


def resolve_default_schedule_datetimes(
    win_start: datetime,
    win_end: datetime,
    default_sleep_hhmm: str,
    default_wake_hhmm: Optional[str] = None,
) -> tuple[datetime, Optional[datetime]]:
    """Resolve daily default sleep/wake HH:MM inside ``[win_start, win_end)``."""
    ws = parse_dt(win_start)
    we = parse_dt(win_end)
    sh, sm = parse_hhmm(default_sleep_hhmm)
    sleep_dt: Optional[datetime] = None
    for base_date in (ws.date(), we.date()):
        cand = datetime.combine(base_date, time(sh, sm))
        if ws <= cand < we:
            sleep_dt = cand
            break
    if sleep_dt is None:
        raise ValueError("default_sleep_time_outside_managed_window")

    wake_text = str(default_wake_hhmm or "").strip() if default_wake_hhmm is not None else ""
    if not wake_text:
        return sleep_dt.replace(microsecond=0), None

    wh, wm = parse_hhmm(wake_text)
    wake_dt = datetime.combine(sleep_dt.date(), time(wh, wm))
    if wake_dt <= sleep_dt:
        wake_dt += timedelta(days=1)
    return sleep_dt.replace(microsecond=0), wake_dt.replace(microsecond=0)


def validate_reschedule_after_alarm(
    now: datetime,
    sleep_at: datetime,
    alarms: Sequence[ExternalAlarm],
    lead_minutes: int,
) -> Optional[ExternalAlarm]:
    """Detect whether ``sleep_at`` falls right before an imminent pending alarm.

    Prevents going back to sleep right before an alarm that is about to ring
    (for example, woken at 05:55 for a 06:00 alarm and rescheduling sleep at 05:57).
    """
    now_local = parse_dt(now)
    sleep_local = parse_dt(sleep_at)
    guard_horizon = max(10, int(lead_minutes) + 5)
    parsed_alarms: list[tuple[datetime, ExternalAlarm]] = []
    for alarm in alarms:
        try:
            alarm_dt = parse_dt(alarm.trigger_at)
        except ValueError:
            continue
        if now_local <= alarm_dt:
            parsed_alarms.append((alarm_dt, alarm))
    parsed_alarms.sort(key=lambda pair: pair[0])

    for alarm_dt, alarm in parsed_alarms:
        if sleep_local <= alarm_dt and (alarm_dt - sleep_local) <= timedelta(minutes=guard_horizon):
            return alarm
    return None


def apply_external_alarms(
    sleep_at: datetime,
    requested_wake_at: Optional[datetime],
    alarms: Sequence[ExternalAlarm],
    lead_minutes: int,
) -> dict[str, Any]:
    """Compute effective wake time, pulling it earlier if an alarm falls during sleep."""
    sleep_local = parse_dt(sleep_at)
    req_wake = parse_dt(requested_wake_at) if requested_wake_at is not None else None
    horizon_end = req_wake if req_wake is not None else sleep_local + timedelta(hours=24)
    lead = timedelta(minutes=max(0, int(lead_minutes)))

    candidates: list[tuple[datetime, ExternalAlarm]] = []
    for alarm in alarms:
        try:
            alarm_dt = parse_dt(alarm.trigger_at)
        except ValueError:
            continue
        if sleep_local < alarm_dt <= horizon_end:
            candidates.append((alarm_dt, alarm))
    candidates.sort(key=lambda pair: pair[0])

    if not candidates:
        return {
            "effective_wake_at": req_wake,
            "override_reason": "",
            "alarm": None,
        }

    earliest_dt, earliest_alarm = candidates[0]
    lead_wake = max(sleep_local + timedelta(minutes=1), earliest_dt - lead)
    if req_wake is None or lead_wake < req_wake:
        return {
            "effective_wake_at": lead_wake.replace(microsecond=0),
            "override_reason": WakeReason.ALARM_EARLY_WAKE.value,
            "alarm": earliest_alarm,
        }
    return {
        "effective_wake_at": req_wake,
        "override_reason": "",
        "alarm": None,
    }


def classify_wake(
    requested_wake_at: Optional[str | datetime],
    effective_wake_at: Optional[str | datetime],
    wake_override_reason: str,
    actual_woke_at: str | datetime,
    grace_minutes: int = 2,
) -> str:
    """Classify why the system woke from a sleep/hibernate session."""
    actual_dt = parse_dt(actual_woke_at)
    effective_dt = parse_dt(effective_wake_at) if effective_wake_at else None

    if effective_dt is None:
        return WakeReason.MANUAL_NO_WAKE_TIME.value

    grace = timedelta(minutes=max(0, int(grace_minutes)))
    if actual_dt < effective_dt - grace:
        return WakeReason.MANUAL_EARLY_WAKE.value

    if wake_override_reason == WakeReason.ALARM_EARLY_WAKE.value:
        return WakeReason.ALARM_EARLY_WAKE.value

    return WakeReason.SCHEDULED.value


def is_periodic_reboot_overdue(
    policy: PowerPolicy,
    now: datetime,
    system_boot_time: Optional[datetime] = None,
) -> bool:
    """Return True when periodic reboot is enabled and elapsed uptime/reboot age meets threshold."""
    if not policy.periodic_reboot_enabled:
        return False
    now_local = parse_dt(now)
    anchor: Optional[datetime] = None
    if policy.last_real_reboot_at:
        try:
            anchor = parse_dt(policy.last_real_reboot_at)
        except ValueError:
            anchor = None
    if anchor is None and system_boot_time is not None:
        anchor = parse_dt(system_boot_time)
    if anchor is None:
        return False
    return (now_local - anchor) >= timedelta(days=max(1, int(policy.periodic_reboot_days)))


def should_trigger_periodic_reboot(
    policy: PowerPolicy,
    now: datetime,
    wake_reason: str,
    system_boot_time: Optional[datetime] = None,
) -> bool:
    """Return True when a scheduled wake should perform a clean periodic restart."""
    if wake_reason != WakeReason.SCHEDULED.value:
        return False
    return is_periodic_reboot_overdue(policy, now, system_boot_time=system_boot_time)


def has_imminent_alarm(
    now: datetime,
    alarms: Sequence[ExternalAlarm],
    horizon_minutes: int = 15,
) -> Optional[ExternalAlarm]:
    """Return the earliest alarm falling inside ``[now, now + horizon_minutes]``."""
    now_local = parse_dt(now)
    cutoff = now_local + timedelta(minutes=max(1, int(horizon_minutes)))
    candidates: list[tuple[datetime, ExternalAlarm]] = []
    for alarm in alarms:
        try:
            alarm_dt = parse_dt(alarm.trigger_at)
        except ValueError:
            continue
        if now_local <= alarm_dt <= cutoff:
            candidates.append((alarm_dt, alarm))
    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0])
    return candidates[0][1]
