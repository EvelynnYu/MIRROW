"""Core orchestration service for windows-power-mcp."""

from __future__ import annotations

import asyncio
import inspect
import logging
from datetime import datetime, timedelta
from typing import Any, Callable, Optional, Sequence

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
from .store import PowerStore, new_id
from .win_backend import SystemPowerBackend, WakeMonitor, WindowsPowerBackend
from .window_math import (
    apply_external_alarms,
    classify_wake,
    format_hhmm,
    has_imminent_alarm,
    is_periodic_reboot_overdue,
    parse_dt,
    resolve_default_schedule_datetimes,
    resolve_plan_datetimes,
    resolve_window,
    should_trigger_periodic_reboot,
    validate_reschedule_after_alarm,
)

logger = logging.getLogger(__name__)


async def _maybe_await(result: Any) -> Any:
    if inspect.isawaitable(result):
        return await result
    return result


class PowerManagementService:
    """Single owner of autonomous sleep/wake plans, timers, safety checks, and resume attribution."""

    def __init__(
        self,
        store: PowerStore,
        *,
        backend: Optional[SystemPowerBackend] = None,
        external_alarms_provider: Optional[Callable[[], Any]] = None,
        busy_guard_provider: Optional[Callable[[PowerPolicy], Any]] = None,
        idle_reboot_guard_provider: Optional[Callable[[PowerPolicy], Any]] = None,
        pre_sleep_hook: Optional[Callable[[], Any]] = None,
        on_wake_event: Optional[Callable[[WakeEvent], Any]] = None,
        on_resume_detected_hook: Optional[Callable[[], Any]] = None,
        on_enter_window: Optional[Callable[[str, datetime, datetime], Any]] = None,
        wait_network_ready: Optional[Callable[[], Any]] = None,
        clock: Callable[[], datetime] = lambda: datetime.now().replace(microsecond=0),
        tick_interval_seconds: float = 15.0,
        enable_wake_monitor: bool = True,
    ):
        self.store = store
        self.backend: SystemPowerBackend = backend or WindowsPowerBackend()
        self.external_alarms_provider = external_alarms_provider
        self.busy_guard_provider = busy_guard_provider
        self.idle_reboot_guard_provider = idle_reboot_guard_provider
        self.pre_sleep_hook = pre_sleep_hook
        self.on_wake_event = on_wake_event
        self.on_resume_detected_hook = on_resume_detected_hook
        self.on_enter_window = on_enter_window
        self.wait_network_ready = wait_network_ready
        self.clock = clock
        self.tick_interval_seconds = max(1.0, float(tick_interval_seconds))
        self._enable_wake_monitor = enable_wake_monitor

        self._running = False
        self._entering_sleep = False
        self._reboot_in_progress = False
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._loop_task: Optional[asyncio.Task[Any]] = None
        self._startup_task: Optional[asyncio.Task[Any]] = None
        self._resume_lock = asyncio.Lock()
        self._tick_lock = asyncio.Lock()
        self._wake_monitor: Optional[WakeMonitor] = None

    async def start(self) -> None:
        if self._running:
            return
        self.store.initialize()
        self._running = True
        self._loop = asyncio.get_running_loop()
        if self._enable_wake_monitor:
            self._wake_monitor = WakeMonitor(self._on_os_resume_signal)
            self._wake_monitor.start()
        self._startup_task = asyncio.create_task(self._recover_on_start(), name="PowerManagerStartupRecovery")
        self._loop_task = asyncio.create_task(self._run_loop(), name="PowerManagerTickLoop")
        logger.info("PowerManagementService started (enabled=%s)", self.store.get_policy().enabled)

    async def stop(self) -> None:
        self._running = False
        if self._wake_monitor is not None:
            self._wake_monitor.stop()
            self._wake_monitor = None
        for task in (self._startup_task, self._loop_task):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await asyncio.wait_for(task, timeout=3.0)
                except (asyncio.CancelledError, asyncio.TimeoutError):
                    pass
        self._startup_task = None
        self._loop_task = None
        logger.info("PowerManagementService stopped")

    def _on_os_resume_signal(self, woke_at: datetime) -> None:
        loop = self._loop
        if loop is not None and loop.is_running():
            asyncio.run_coroutine_threadsafe(self.handle_resume_detected(woke_at), loop)

    async def _run_loop(self) -> None:
        while self._running:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("PowerManagementService tick failed")
            await asyncio.sleep(self.tick_interval_seconds)

    async def _recover_on_start(self) -> None:
        try:
            open_session = self.store.get_open_sleep_session()
            if open_session is not None:
                await self.handle_resume_detected(self.clock())
                return
            unnotified = self.store.get_unnotified_completed_session()
            if unnotified is not None and unnotified.actual_woke_at:
                age = self.clock() - parse_dt(unnotified.actual_woke_at)
                if timedelta(0) <= age <= timedelta(minutes=30):
                    await self._dispatch_wake_notification(unnotified)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("PowerManagementService startup recovery failed")

    async def _load_alarms(self) -> list[ExternalAlarm]:
        if self.external_alarms_provider is None:
            return []
        try:
            raw = await _maybe_await(self.external_alarms_provider())
            return list(raw or [])
        except Exception:
            logger.warning("Failed to load external alarms", exc_info=True)
            return []

    async def _run_guard_provider(
        self,
        provider: Callable[[PowerPolicy], Any],
        policy: PowerPolicy,
    ) -> SafetyCheckResult:
        try:
            result = await _maybe_await(provider(policy))
            if isinstance(result, SafetyCheckResult):
                return result
            if isinstance(result, dict):
                return SafetyCheckResult(
                    allowed=bool(result.get("allowed", True)),
                    reason=str(result.get("reason") or ""),
                    retry_after_seconds=int(result.get("retry_after_seconds") or 60),
                    exempt_max_defer=bool(result.get("exempt_max_defer", False)),
                )
        except Exception as exc:
            return SafetyCheckResult(allowed=False, reason=f"safety_check_error:{type(exc).__name__}", retry_after_seconds=60)
        return SafetyCheckResult(allowed=True)

    async def _check_safety(self, policy: PowerPolicy) -> SafetyCheckResult:
        if self.busy_guard_provider is None:
            return SafetyCheckResult(allowed=True)
        return await self._run_guard_provider(self.busy_guard_provider, policy)

    async def _check_idle_reboot_safety(self, policy: PowerPolicy) -> SafetyCheckResult:
        if self.idle_reboot_guard_provider is None:
            return SafetyCheckResult(allowed=False, reason="no_idle_reboot_guard")
        return await self._run_guard_provider(self.idle_reboot_guard_provider, policy)

    # ── Public API ──────────────────────────────────────

    def get_policy(self) -> PowerPolicy:
        return self.store.get_policy()

    def update_policy(self, patch: dict[str, Any]) -> PowerPolicy:
        current = self.store.get_policy().to_dict()
        merged = dict(current)
        for key in (
            "enabled",
            "window_start",
            "window_end",
            "sleep_mode",
            "alarm_lead_minutes",
            "periodic_reboot_enabled",
            "periodic_reboot_days",
            "overdue_reboot_idle_seconds",
            "safety_idle_seconds",
            "wake_grace_minutes",
            "wake_task_name",
            "max_defer_minutes",
        ):
            if key in patch and patch[key] is not None:
                merged[key] = patch[key]
        for key in ("default_sleep_time", "default_wake_time"):
            if key in patch:
                raw_val = patch[key]
                text = str(raw_val).strip() if raw_val is not None else ""
                merged[key] = format_hhmm(text) if text else None
        merged["window_start"] = format_hhmm(str(merged["window_start"]))
        merged["window_end"] = format_hhmm(str(merged["window_end"]))
        if merged["window_start"] == merged["window_end"]:
            raise ValueError("window_start and window_end must differ")
        if merged.get("default_sleep_time") is None:
            merged["default_wake_time"] = None
        else:
            _, _, test_ws, test_we = resolve_window(self.clock(), merged["window_start"], merged["window_end"])
            try:
                resolve_default_schedule_datetimes(
                    test_ws,
                    test_we,
                    merged["default_sleep_time"],
                    merged.get("default_wake_time"),
                )
            except ValueError as exc:
                raise ValueError("default_sleep_time must fall inside the managed window") from exc
        policy = PowerPolicy.from_dict(merged)
        now_str = self.clock().isoformat(timespec="seconds")
        saved = self.store.save_policy(policy, updated_at=now_str)
        if not saved.enabled:
            active = self.store.get_active_plan()
            if active and active.status == PlanStatus.SCHEDULED.value:
                self.store.cancel_scheduled_plans(reason="policy_disabled", updated_at=now_str)
                self.backend.cancel_wake_timer(saved.wake_task_name)
        elif any(
            current.get(k) != saved.to_dict().get(k)
            for k in ("default_sleep_time", "default_wake_time", "window_start", "window_end")
        ):
            self.store.cancel_default_scheduled_plans(reason="default_policy_updated", updated_at=now_str)
        return saved

    async def get_status(self) -> dict[str, Any]:
        now = self.clock()
        policy = self.store.get_policy()
        in_window, window_key, win_start, win_end = resolve_window(now, policy.window_start, policy.window_end)
        window_state = self.store.get_window_state(window_key)
        active_plan = self.store.get_active_plan()
        latest_session = self.store.get_latest_session()
        alarms = await self._load_alarms()
        boot_time = self.backend.get_system_uptime_boot_time()
        return {
            "now": now.isoformat(timespec="seconds"),
            "policy": policy.to_dict(),
            "in_managed_window": in_window,
            "window_key": window_key,
            "window_start": win_start.isoformat(timespec="seconds"),
            "window_end": win_end.isoformat(timespec="seconds"),
            "window_state": window_state,
            "active_plan": active_plan.to_dict() if active_plan else None,
            "latest_session": latest_session.to_dict() if latest_session else None,
            "upcoming_alarms": [item.to_dict() for item in alarms],
            "system_boot_time": boot_time.isoformat(timespec="seconds") if boot_time else None,
            "is_sleeping_now": self._entering_sleep,
        }

    def get_history(self, limit: int = 30) -> list[dict[str, Any]]:
        return [item.to_dict() for item in self.store.list_sessions(limit=limit)]

    def inspect_readiness(self) -> dict[str, Any]:
        return self.backend.inspect_readiness()

    async def set_schedule(
        self,
        sleep_at: str,
        wake_at: Optional[str] = None,
        *,
        note: str = "",
        source: str = "agent",
    ) -> dict[str, Any]:
        now = self.clock()
        policy = self.store.get_policy()
        if not policy.enabled:
            return {
                "ok": False,
                "error": "power_management_disabled",
                "message": "Autonomous power management is currently disabled.",
            }

        try:
            sleep_dt, wake_dt = resolve_plan_datetimes(now, sleep_at, wake_at)
        except ValueError as exc:
            return {"ok": False, "error": str(exc), "message": f"Invalid schedule time: {exc}"}

        alarms = await self._load_alarms()
        conflict = validate_reschedule_after_alarm(now, sleep_dt, alarms, policy.alarm_lead_minutes)
        if conflict is not None:
            return {
                "ok": False,
                "error": "pending_alarm_before_sleep",
                "message": (
                    f"An upcoming alarm '{conflict.title}' fires at {conflict.trigger_at}. "
                    "Schedule sleep after the alarm completes."
                ),
                "alarm": conflict.to_dict(),
            }

        override = apply_external_alarms(sleep_dt, wake_dt, alarms, policy.alarm_lead_minutes)
        effective_wake_dt: Optional[datetime] = override["effective_wake_at"]
        override_alarm: Optional[ExternalAlarm] = override["alarm"]
        override_reason: str = override["override_reason"]

        in_window, window_key, _, _ = resolve_window(sleep_dt, policy.window_start, policy.window_end)
        if not in_window:
            return {
                "ok": False,
                "error": "sleep_at_outside_managed_window",
                "message": (
                    f"sleep_at {sleep_dt.isoformat(timespec='seconds')} is outside "
                    f"the managed window ({policy.window_start}~{policy.window_end})."
                ),
                "managed_window": f"{policy.window_start}~{policy.window_end}",
            }
        now_str = now.isoformat(timespec="seconds")
        self.store.cancel_scheduled_plans(reason="replaced", updated_at=now_str)

        plan = PowerPlan(
            plan_id=new_id("plan"),
            window_key=window_key,
            status=PlanStatus.SCHEDULED.value,
            sleep_at=sleep_dt.isoformat(timespec="seconds"),
            requested_wake_at=wake_dt.isoformat(timespec="seconds") if wake_dt else None,
            effective_wake_at=effective_wake_dt.isoformat(timespec="seconds") if effective_wake_dt else None,
            wake_override_reason=override_reason,
            wake_override_alarm_id=override_alarm.alarm_id if override_alarm else "",
            wake_override_alarm_title=override_alarm.title if override_alarm else "",
            wake_override_alarm_at=override_alarm.trigger_at if override_alarm else None,
            note=str(note or "").strip()[:500],
            source=str(source or "agent").strip()[:40],
            created_at=now_str,
            updated_at=now_str,
        )
        self.store.save_plan(plan)
        if plan.source != "default_schedule":
            if in_window:
                self.store.mark_window_prompted(window_key, source=f"scheduled:{plan.source}", at=now_str)
            # Keep the current window prompted too when planning slightly before start
            cur_in_window, cur_key, _, _ = resolve_window(now, policy.window_start, policy.window_end)
            if cur_in_window:
                self.store.mark_window_prompted(cur_key, source=f"scheduled:{plan.source}", at=now_str)

        return {
            "ok": True,
            "plan": plan.to_dict(),
            "alarm_override": {
                "applied": bool(override_alarm),
                "reason": override_reason,
                "alarm": override_alarm.to_dict() if override_alarm else None,
                "effective_wake_at": plan.effective_wake_at,
            },
            "upcoming_alarms": [item.to_dict() for item in alarms],
        }

    async def ensure_default_schedule(self) -> Optional[dict[str, Any]]:
        now = self.clock()
        policy = self.store.get_policy()
        if not policy.enabled or not policy.default_sleep_time:
            return None
        if self.store.get_active_plan() is not None:
            return None
        _, window_key, win_start, win_end = resolve_window(now, policy.window_start, policy.window_end)
        if self.store.get_window_state(window_key).get("declined_at"):
            return None
        if self.store.has_effective_plan_for_window(window_key):
            return None
        try:
            sleep_dt, wake_dt = resolve_default_schedule_datetimes(
                win_start,
                win_end,
                policy.default_sleep_time,
                policy.default_wake_time,
            )
        except ValueError:
            return None
        if sleep_dt < now - timedelta(minutes=2) or (sleep_dt - now) > timedelta(hours=24):
            return None
        return await self.set_schedule(
            sleep_dt.isoformat(timespec="seconds"),
            wake_dt.isoformat(timespec="seconds") if wake_dt else None,
            note="Daily default rest schedule",
            source="default_schedule",
        )

    async def cancel_schedule(self, *, reason: str = "cancelled") -> dict[str, Any]:
        now_str = self.clock().isoformat(timespec="seconds")
        policy = self.store.get_policy()
        count = self.store.cancel_scheduled_plans(reason=reason, updated_at=now_str)
        timer_res = self.backend.cancel_wake_timer(policy.wake_task_name)
        return {"ok": True, "cancelled_count": count, "timer_cancelled": bool(timer_res.get("ok"))}

    async def decline_current_window(self, *, reason: str = "") -> dict[str, Any]:
        now = self.clock()
        policy = self.store.get_policy()
        in_window, window_key, _, _ = resolve_window(now, policy.window_start, policy.window_end)
        now_str = now.isoformat(timespec="seconds")
        cancelled = self.store.cancel_scheduled_plans(reason=reason or "declined", updated_at=now_str)
        self.backend.cancel_wake_timer(policy.wake_task_name)
        self.store.mark_window_declined(window_key, at=now_str)
        return {
            "ok": True,
            "window_key": window_key,
            "in_managed_window": in_window,
            "cancelled_count": cancelled,
        }

    # ── Tick & Lifecycle ────────────────────────────────

    async def tick(self) -> dict[str, Any]:
        async with self._tick_lock:
            now = self.clock()
            policy = self.store.get_policy()
            if not policy.enabled:
                return {"action": "disabled"}

            # 1. If an unclosed sleep session exists and we are not inside enter_sleep, settle resume first.
            open_session = self.store.get_open_sleep_session()
            if open_session is not None and not self._entering_sleep:
                await self.handle_resume_detected(now)
                return {"action": "resume_recovered"}

            # 2. Seed daily default schedule if configured, then check managed window entry activation.
            await self.ensure_default_schedule()
            in_window, window_key, win_start, win_end = resolve_window(now, policy.window_start, policy.window_end)
            active_plan = self.store.get_active_plan()
            if (
                in_window
                and (
                    active_plan is None
                    or (active_plan.source == "default_schedule" and active_plan.status == PlanStatus.SCHEDULED.value)
                )
                and self.on_enter_window is not None
            ):
                wstate = self.store.get_window_state(window_key)
                if not wstate.get("prompted_at") and not wstate.get("declined_at"):
                    outcome = await _maybe_await(self.on_enter_window(window_key, win_start, win_end))
                    accepted = True if outcome is None else bool(
                        outcome.get("accepted", True) if isinstance(outcome, dict) else outcome
                    )
                    if accepted:
                        self.store.mark_window_prompted(
                            window_key,
                            source="window_enter",
                            at=now.isoformat(timespec="seconds"),
                        )
                        return {"action": "window_activated", "window_key": window_key, "outcome": outcome}

            # 2.5 Check conservative managed-window overdue idle auto-reboot fallback.
            if in_window:
                reboot_res = await self._maybe_trigger_overdue_idle_reboot(policy, now, window_key, active_plan)
                if reboot_res is not None:
                    return reboot_res

            # 3. Check due scheduled plan.
            if active_plan and active_plan.status == PlanStatus.SCHEDULED.value:
                sleep_dt = parse_dt(active_plan.sleep_at)
                if sleep_dt > now:
                    return {"action": "waiting_sleep_time", "sleep_at": active_plan.sleep_at}

                if active_plan.deferred_until:
                    try:
                        if parse_dt(active_plan.deferred_until) > now:
                            return {"action": "deferred_wait", "deferred_until": active_plan.deferred_until}
                    except ValueError:
                        pass

                if not in_window:
                    active_plan.status = PlanStatus.CANCELLED.value
                    active_plan.defer_reason = "outside_managed_window"
                    active_plan.deferred_until = None
                    active_plan.updated_at = now.isoformat(timespec="seconds")
                    self.store.save_plan(active_plan)
                    return {"action": "plan_cancelled_outside_window", "plan_id": active_plan.plan_id}

                safety = await self._check_safety(policy)
                expired_by_defer = (now - sleep_dt) > timedelta(minutes=policy.max_defer_minutes)
                if not safety.allowed:
                    if expired_by_defer and not getattr(safety, "exempt_max_defer", False):
                        prev_reason = str(active_plan.defer_reason or "").strip()
                        active_plan.status = PlanStatus.CANCELLED.value
                        active_plan.defer_reason = (
                            f"expired_max_defer:{prev_reason}"
                            if prev_reason and not prev_reason.startswith("expired_max_defer")
                            else (prev_reason or "expired_max_defer")
                        )
                        active_plan.updated_at = now.isoformat(timespec="seconds")
                        self.store.save_plan(active_plan)
                        return {"action": "plan_expired", "plan_id": active_plan.plan_id}
                    defer_dt = now + timedelta(seconds=max(15, safety.retry_after_seconds))
                    active_plan.defer_reason = safety.reason or "busy"
                    active_plan.deferred_until = defer_dt.isoformat(timespec="seconds")
                    active_plan.updated_at = now.isoformat(timespec="seconds")
                    self.store.save_plan(active_plan)
                    return {"action": "deferred", "reason": active_plan.defer_reason}

                prev_reason = str(active_plan.defer_reason or "").strip()
                exempt_prev_defer = (
                    prev_reason in {"waiting_covenant_day_end", "waiting_auto_sleep_day_end"}
                    or prev_reason.startswith("active_background_tasks:")
                )
                if expired_by_defer and not exempt_prev_defer:
                    active_plan.status = PlanStatus.CANCELLED.value
                    active_plan.defer_reason = (
                        f"expired_max_defer:{prev_reason}"
                        if prev_reason and not prev_reason.startswith("expired_max_defer")
                        else (prev_reason or "expired_max_defer")
                    )
                    active_plan.updated_at = now.isoformat(timespec="seconds")
                    self.store.save_plan(active_plan)
                    return {"action": "plan_expired", "plan_id": active_plan.plan_id}

                return await self._execute_sleep(policy, active_plan, now)

            return {"action": "idle"}

    async def _maybe_trigger_overdue_idle_reboot(
        self,
        policy: PowerPolicy,
        now: datetime,
        window_key: str,
        active_plan: Optional[PowerPlan],
    ) -> Optional[dict[str, Any]]:
        if self._entering_sleep or self._reboot_in_progress:
            return None
        boot_time = self.backend.get_system_uptime_boot_time()
        if not is_periodic_reboot_overdue(policy, now, system_boot_time=boot_time):
            return None
        alarms = await self._load_alarms()
        horizon = max(15, int(policy.alarm_lead_minutes) + 10)
        if has_imminent_alarm(now, alarms, horizon_minutes=horizon) is not None:
            return None
        safety = await self._check_idle_reboot_safety(policy)
        if not safety.allowed:
            return None

        if self.pre_sleep_hook is not None:
            try:
                await _maybe_await(self.pre_sleep_hook())
            except Exception:
                logger.warning("pre_sleep_hook failed before overdue idle reboot", exc_info=True)

        now_str = now.isoformat(timespec="seconds")
        prev_reboot_at = policy.last_real_reboot_at
        policy.last_real_reboot_at = now_str
        self.store.save_policy(policy, updated_at=now_str)

        res = self.backend.trigger_restart(
            delay_seconds=25,
            reason="Overdue periodic clean restart during managed idle window",
        )
        if not res.get("ok"):
            logger.warning("Overdue idle reboot trigger_restart failed: %s", res.get("error"))
            policy.last_real_reboot_at = prev_reboot_at
            self.store.save_policy(policy, updated_at=now_str)
            return None

        boot_str = boot_time.isoformat(timespec="seconds") if boot_time else "unknown"
        session = SleepSessionRecord(
            session_id=new_id("reboot"),
            plan_id=active_plan.plan_id if active_plan else "",
            window_key=window_key,
            sleep_mode="reboot",
            slept_at=now_str,
            requested_wake_at=None,
            effective_wake_at=None,
            actual_woke_at=now_str,
            wake_reason=WakeReason.OVERDUE_IDLE_REBOOT.value,
            wake_detail=f"overdue_idle_reboot; boot_time={boot_str}; triggered_at={now_str}",
            notified=True,
            reboot_triggered=True,
            in_managed_window_on_wake=True,
            created_at=now_str,
        )
        self.store.save_session(session)
        self._reboot_in_progress = True
        return {"action": "overdue_idle_reboot_triggered", "session_id": session.session_id}

    async def _execute_sleep(self, policy: PowerPolicy, plan: PowerPlan, now: datetime) -> dict[str, Any]:
        # Recompute external alarms fresh right before suspending.
        alarms = await self._load_alarms()
        req_wake_dt = parse_dt(plan.requested_wake_at) if plan.requested_wake_at else None
        override = apply_external_alarms(now, req_wake_dt, alarms, policy.alarm_lead_minutes)
        effective_wake_dt: Optional[datetime] = override["effective_wake_at"]
        override_alarm: Optional[ExternalAlarm] = override["alarm"]

        if override_alarm is not None:
            plan.wake_override_reason = override["override_reason"]
            plan.wake_override_alarm_id = override_alarm.alarm_id
            plan.wake_override_alarm_title = override_alarm.title
            plan.wake_override_alarm_at = override_alarm.trigger_at
        plan.effective_wake_at = effective_wake_dt.isoformat(timespec="seconds") if effective_wake_dt else None

        if effective_wake_dt is not None and effective_wake_dt <= now + timedelta(minutes=2):
            plan.status = PlanStatus.CANCELLED.value
            plan.defer_reason = "alarm_imminent"
            plan.updated_at = now.isoformat(timespec="seconds")
            self.store.save_plan(plan)
            return {"action": "cancelled_alarm_imminent", "plan_id": plan.plan_id}

        if effective_wake_dt is not None:
            timer_res = self.backend.schedule_wake_timer(effective_wake_dt, policy.wake_task_name)
            if not timer_res.get("ok"):
                defer_dt = now + timedelta(seconds=60)
                plan.defer_reason = f"wake_timer_failed:{timer_res.get('error', 'unknown')}"
                plan.deferred_until = defer_dt.isoformat(timespec="seconds")
                plan.updated_at = now.isoformat(timespec="seconds")
                self.store.save_plan(plan)
                return {"action": "wake_timer_error", "error": timer_res.get("error")}

        now_str = now.isoformat(timespec="seconds")
        plan.status = PlanStatus.SLEEPING.value
        plan.defer_reason = ""
        plan.deferred_until = None
        plan.updated_at = now_str
        self.store.save_plan(plan)

        session = SleepSessionRecord(
            session_id=new_id("sleep"),
            plan_id=plan.plan_id,
            window_key=plan.window_key,
            sleep_mode=policy.sleep_mode,
            slept_at=now_str,
            requested_wake_at=plan.requested_wake_at,
            effective_wake_at=plan.effective_wake_at,
            alarm_id=plan.wake_override_alarm_id,
            alarm_title=plan.wake_override_alarm_title,
            alarm_at=plan.wake_override_alarm_at,
            created_at=now_str,
        )
        self.store.save_session(session)

        if self.pre_sleep_hook is not None:
            try:
                await _maybe_await(self.pre_sleep_hook())
            except Exception:
                logger.warning("pre_sleep_hook failed", exc_info=True)

        self._entering_sleep = True
        try:
            sleep_res = await asyncio.to_thread(self.backend.enter_sleep, policy.sleep_mode)
        finally:
            self._entering_sleep = False

        if not sleep_res.get("ok", True):
            session.actual_woke_at = self.clock().isoformat(timespec="seconds")
            session.wake_reason = WakeReason.UNEXPECTED_RESUME.value
            session.wake_detail = f"enter_sleep_failed:{sleep_res.get('error', 'unknown')}"
            session.notified = True
            self.store.save_session(session)
            plan.status = PlanStatus.INTERRUPTED.value
            plan.updated_at = session.actual_woke_at
            self.store.save_plan(plan)
            if effective_wake_dt is not None:
                self.backend.cancel_wake_timer(policy.wake_task_name)
            return {"action": "sleep_failed", "error": sleep_res.get("error")}

        # On Windows SetSuspendState returns once resumed. Handle resume immediately & idempotently.
        await self.handle_resume_detected(self.clock())
        return {"action": "slept_and_resumed", "session_id": session.session_id}

    async def handle_resume_detected(self, woke_at: Optional[datetime] = None) -> Optional[WakeEvent]:
        async with self._resume_lock:
            open_session = self.store.get_open_sleep_session()
            if open_session is None:
                return None

            keep_awake = getattr(self.backend, "keep_awake_after_resume", None)
            if callable(keep_awake):
                try:
                    keep_awake()
                except Exception:
                    logger.debug("keep_awake_after_resume failed", exc_info=True)

            if self.on_resume_detected_hook is not None:
                try:
                    await _maybe_await(self.on_resume_detected_hook())
                except Exception:
                    logger.debug("on_resume_detected_hook failed", exc_info=True)

            now = woke_at or self.clock()
            now_str = now.isoformat(timespec="seconds")
            policy = self.store.get_policy()
            plan = self.store.get_plan(open_session.plan_id)

            wake_reason = classify_wake(
                open_session.requested_wake_at,
                open_session.effective_wake_at,
                plan.wake_override_reason if plan else (WakeReason.ALARM_EARLY_WAKE.value if open_session.alarm_id else ""),
                now,
                grace_minutes=policy.wake_grace_minutes,
            )

            extra_detail = ""
            if wake_reason == WakeReason.MANUAL_EARLY_WAKE.value:
                inspect_fn = getattr(self.backend, "inspect_recent_wake_source", None)
                if callable(inspect_fn):
                    try:
                        wake_src = await asyncio.to_thread(inspect_fn, now)
                        if isinstance(wake_src, dict) and wake_src.get("classification") == "spurious_unknown":
                            wake_reason = WakeReason.SPURIOUS_HARDWARE_WAKE.value
                            extra_detail = "os_wake_source=unknown_hardware_glitch"
                    except Exception:
                        logger.debug("inspect_recent_wake_source failed", exc_info=True)

            if open_session.effective_wake_at and wake_reason in (
                WakeReason.MANUAL_EARLY_WAKE.value,
                WakeReason.MANUAL_NO_WAKE_TIME.value,
                WakeReason.SPURIOUS_HARDWARE_WAKE.value,
            ):
                self.backend.cancel_wake_timer(policy.wake_task_name)

            in_window, _, _, win_end = resolve_window(now, policy.window_start, policy.window_end)
            boot_time = self.backend.get_system_uptime_boot_time()
            reboot_needed = should_trigger_periodic_reboot(policy, now, wake_reason, system_boot_time=boot_time)

            detail_parts = [f"slept_at={open_session.slept_at}", f"woke_at={now_str}"]
            if open_session.alarm_title:
                detail_parts.append(f"alarm={open_session.alarm_title}@{open_session.alarm_at}")
            if extra_detail:
                detail_parts.append(extra_detail)
            open_session.actual_woke_at = now_str
            open_session.wake_reason = wake_reason
            open_session.wake_detail = "; ".join(detail_parts)
            open_session.in_managed_window_on_wake = in_window
            open_session.reboot_triggered = reboot_needed
            open_session.notified = False
            self.store.save_session(open_session)

            if plan is not None:
                plan.status = (
                    PlanStatus.INTERRUPTED.value
                    if wake_reason in (
                        WakeReason.MANUAL_EARLY_WAKE.value,
                        WakeReason.SPURIOUS_HARDWARE_WAKE.value,
                        WakeReason.UNEXPECTED_RESUME.value,
                    )
                    else PlanStatus.COMPLETED.value
                )
                plan.updated_at = now_str
                self.store.save_plan(plan)

            if reboot_needed:
                policy.last_real_reboot_at = now_str
                self.store.save_policy(policy, updated_at=now_str)
                res = self.backend.trigger_restart(
                    delay_seconds=25,
                    reason="Scheduled periodic clean restart after managed sleep wake",
                )
                if res.get("ok"):
                    # Wake notification will be dispatched cleanly right after reboot startup.
                    return WakeEvent(
                        session=open_session,
                        plan=plan,
                        wake_reason=wake_reason,
                        in_managed_window=in_window,
                        next_window_end=win_end.isoformat(timespec="seconds") if in_window else None,
                        upcoming_alarms=await self._load_alarms(),
                    )
                open_session.reboot_triggered = False
                self.store.save_session(open_session)

            return await self._dispatch_wake_notification(open_session, plan=plan)

    async def _dispatch_wake_notification(
        self,
        session: SleepSessionRecord,
        *,
        plan: Optional[PowerPlan] = None,
    ) -> WakeEvent:
        if self.wait_network_ready is not None:
            try:
                await _maybe_await(self.wait_network_ready())
            except Exception:
                logger.warning("wait_network_ready failed", exc_info=True)

        policy = self.store.get_policy()
        now = parse_dt(session.actual_woke_at) if session.actual_woke_at else self.clock()
        in_window, _, _, win_end = resolve_window(now, policy.window_start, policy.window_end)
        if plan is None and session.plan_id:
            plan = self.store.get_plan(session.plan_id)

        event = WakeEvent(
            session=session,
            plan=plan,
            wake_reason=session.wake_reason,
            in_managed_window=in_window,
            next_window_end=win_end.isoformat(timespec="seconds") if in_window else None,
            upcoming_alarms=await self._load_alarms(),
        )
        if self.on_wake_event is not None:
            try:
                await _maybe_await(self.on_wake_event(event))
                self.store.mark_session_notified(session.session_id, True)
                session.notified = True
            except Exception:
                logger.exception("on_wake_event failed")
        else:
            self.store.mark_session_notified(session.session_id, True)
            session.notified = True
        return event
