"""Integration tests for PowerManagementService and FastMCP server (zero OS calls)."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from windows_power_mcp.models import ExternalAlarm, PlanStatus, PowerPolicy, SafetyCheckResult, WakeReason
from windows_power_mcp.server import create_server
from windows_power_mcp.service import PowerManagementService
from windows_power_mcp.store import PowerStore
from windows_power_mcp.win_backend import FakePowerBackend, _classify_os_wake_events


class ServiceAndMcpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "power.db"
        self.store = PowerStore(self.db_path)
        self.store.initialize()
        self.now = datetime(2026, 12, 13, 1, 5, 0)
        self.backend = FakePowerBackend(boot_time=self.now - timedelta(days=2))
        self.alarms: list[ExternalAlarm] = []
        self.safety = SafetyCheckResult(allowed=True)
        self.wake_events = []
        self.window_entries = []

    def tearDown(self):
        self.tmp.cleanup()

    def _service(
        self,
        *,
        idle_reboot_guard_provider=None,
        pre_sleep_hook=None,
        on_resume_detected_hook=None,
    ) -> PowerManagementService:
        return PowerManagementService(
            self.store,
            backend=self.backend,
            external_alarms_provider=lambda: list(self.alarms),
            busy_guard_provider=lambda _p: self.safety,
            idle_reboot_guard_provider=idle_reboot_guard_provider,
            pre_sleep_hook=pre_sleep_hook,
            on_wake_event=lambda ev: self.wake_events.append(ev),
            on_resume_detected_hook=on_resume_detected_hook,
            on_enter_window=lambda wk, s, e: self.window_entries.append((wk, s, e)) or {"accepted": True},
            clock=lambda: self.now,
            enable_wake_monitor=False,
        )

    def test_window_entry_triggers_once_per_window(self):
        svc = self._service()
        self.assertEqual(asyncio.run(svc.tick())["action"], "disabled")

        svc.update_policy({"enabled": True, "window_start": "01:00", "window_end": "09:00"})
        res1 = asyncio.run(svc.tick())
        self.assertEqual(res1["action"], "window_activated")
        self.assertEqual(len(self.window_entries), 1)

        res2 = asyncio.run(svc.tick())
        self.assertEqual(res2["action"], "idle")
        self.assertEqual(len(self.window_entries), 1)

    def test_schedule_defers_when_busy_then_sleeps_and_wakes_with_alarm_override(self):
        svc = self._service()
        svc.update_policy({
            "enabled": True,
            "window_start": "01:00",
            "window_end": "09:00",
            "sleep_mode": "sleep",
            "alarm_lead_minutes": 5,
            "periodic_reboot_enabled": False,
        })
        self.alarms = [ExternalAlarm(alarm_id="alm1", title="Breakfast", trigger_at="2026-12-13T06:00:00")]

        sched = asyncio.run(svc.set_schedule("2026-12-13T02:00:00", "2026-12-13T08:30:00", note="rest"))
        self.assertTrue(sched["ok"])
        self.assertTrue(sched["alarm_override"]["applied"])
        self.assertEqual(sched["plan"]["effective_wake_at"], "2026-12-13T05:55:00")

        # Advance to sleep time while user is busy
        self.now = datetime(2026, 12, 13, 2, 0, 0)
        self.safety = SafetyCheckResult(allowed=False, reason="user_active", retry_after_seconds=60)
        res_defer = asyncio.run(svc.tick())
        self.assertEqual(res_defer["action"], "deferred")
        self.assertEqual(len(self.backend.sleep_calls), 0)

        # Still inside retry backoff
        self.now = datetime(2026, 12, 13, 2, 0, 30)
        self.assertEqual(asyncio.run(svc.tick())["action"], "deferred_wait")

        # User becomes idle -> schedules WakeToRun, enters sleep, simulates resume at 05:55:05
        self.now = datetime(2026, 12, 13, 2, 1, 0)
        self.safety = SafetyCheckResult(allowed=True)

        def simulate_resume(_mode):
            self.now = datetime(2026, 12, 13, 5, 55, 5)

        self.backend.on_enter_sleep = simulate_resume
        res_sleep = asyncio.run(svc.tick())
        self.assertEqual(res_sleep["action"], "slept_and_resumed")
        self.assertEqual(len(self.backend.scheduled_timers), 1)
        self.assertEqual(self.backend.scheduled_timers[0]["wake_at"], "2026-12-13T05:55:00")
        self.assertEqual(len(self.wake_events), 1)
        ev = self.wake_events[0]
        self.assertEqual(ev.wake_reason, WakeReason.ALARM_EARLY_WAKE.value)
        self.assertTrue(ev.in_managed_window)
        self.assertEqual(ev.session.alarm_title, "Breakfast")

        # Rescheduling before the 06:00 alarm fires is blocked; after 06:00 is allowed
        bad_resched = asyncio.run(svc.set_schedule("2026-12-13T05:57:00", "2026-12-13T08:00:00"))
        self.assertFalse(bad_resched["ok"])
        self.assertEqual(bad_resched["error"], "pending_alarm_before_sleep")

        good_resched = asyncio.run(svc.set_schedule("2026-12-13T06:10:00", "2026-12-13T08:30:00"))
        self.assertTrue(good_resched["ok"])

    def test_manual_early_wake_cancels_obsolete_timer_and_no_wake_time_records_correctly(self):
        svc = self._service()
        svc.update_policy({"enabled": True, "periodic_reboot_enabled": False})
        asyncio.run(svc.set_schedule("2026-12-13T01:05:00", "2026-12-13T08:30:00"))

        def manual_early(_mode):
            self.now = datetime(2026, 12, 13, 4, 30, 0)

        self.backend.on_enter_sleep = manual_early
        asyncio.run(svc.tick())
        self.assertEqual(self.wake_events[-1].wake_reason, WakeReason.MANUAL_EARLY_WAKE.value)
        self.assertIn("WindowsPowerMCP_WakeTimer", self.backend.cancelled_timers)

        # Second schedule without wake time
        self.now = datetime(2026, 12, 13, 4, 40, 0)
        sched2 = asyncio.run(svc.set_schedule("2026-12-13T04:40:00", None, note="no alarm wake"))
        self.assertTrue(sched2["ok"])
        self.assertIsNone(sched2["plan"]["effective_wake_at"])

        def manual_resume(_mode):
            self.now = datetime(2026, 12, 13, 7, 15, 0)

        self.backend.on_enter_sleep = manual_resume
        asyncio.run(svc.tick())
        self.assertEqual(self.wake_events[-1].wake_reason, WakeReason.MANUAL_NO_WAKE_TIME.value)
        self.assertEqual(len(svc.get_history()), 2)

    def test_periodic_reboot_defers_notification_until_startup_recovery(self):
        self.backend.boot_time = self.now - timedelta(days=6)
        svc = self._service()
        svc.update_policy({
            "enabled": True,
            "periodic_reboot_enabled": True,
            "periodic_reboot_days": 5,
        })
        asyncio.run(svc.set_schedule("2026-12-13T01:05:00", "2026-12-13T08:00:00"))

        def on_sleep(_mode):
            self.now = datetime(2026, 12, 13, 8, 0, 10)

        self.backend.on_enter_sleep = on_sleep
        asyncio.run(svc.tick())

        self.assertEqual(len(self.backend.restart_calls), 1)
        self.assertEqual(len(self.wake_events), 0)
        latest = self.store.get_latest_session()
        self.assertTrue(latest.reboot_triggered)
        self.assertFalse(latest.notified)

        # Simulate process start after reboot (2 minutes later)
        self.now = datetime(2026, 12, 13, 8, 2, 0)
        svc2 = self._service()
        asyncio.run(svc2._recover_on_start())
        self.assertEqual(len(self.wake_events), 1)
        self.assertEqual(self.wake_events[0].wake_reason, WakeReason.SCHEDULED.value)
        self.assertTrue(self.store.get_latest_session().notified)

    def test_mcp_server_exposes_tools_and_resources(self):
        svc = self._service()
        server = create_server(svc)

        async def run():
            tools = await server.list_tools()
            names = {tool.name for tool in tools}
            self.assertEqual(
                names,
                {
                    "get_power_status",
                    "set_power_schedule",
                    "cancel_power_schedule",
                    "decline_window_sleep",
                    "get_sleep_history",
                    "update_power_policy",
                    "inspect_windows_power_readiness",
                },
            )
            resources = await server.list_resources()
            uris = {str(res.uri) for res in resources}
            self.assertEqual(uris, {"power://status", "power://history"})

            await server.call_tool("update_power_policy", {"enabled": True, "sleep_mode": "sleep"})
            _, scheduled = await server.call_tool(
                "set_power_schedule",
                {"sleep_at": "2026-12-13T02:00:00", "wake_at": "2026-12-13T08:00:00"},
            )
            self.assertTrue(scheduled["ok"])
            _, readiness = await server.call_tool("inspect_windows_power_readiness", {})
            self.assertTrue(readiness["supports_s3_sleep"])
            _, status = await server.call_tool("get_power_status", {})
            self.assertEqual(status["active_plan"]["status"], PlanStatus.SCHEDULED.value)
            _, cancelled = await server.call_tool("cancel_power_schedule", {"reason": "test"})
            self.assertEqual(cancelled["cancelled_count"], 1)

        asyncio.run(run())

    def test_sleep_at_requires_window_wake_at_can_extend_and_resume_keeps_awake(self):
        svc = self._service()
        svc.update_policy({"enabled": True, "window_start": "01:00", "window_end": "09:00", "periodic_reboot_enabled": False})

        # sleep_at outside managed window -> rejected
        bad = asyncio.run(svc.set_schedule("2026-12-13T12:00:00", "2026-12-13T14:00:00"))
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error"], "sleep_at_outside_managed_window")

        # sleep_at inside managed window, wake_at after window_end -> allowed
        good = asyncio.run(svc.set_schedule("2026-12-13T02:00:00", "2026-12-13T10:30:00"))
        self.assertTrue(good["ok"])
        self.assertEqual(good["plan"]["effective_wake_at"], "2026-12-13T10:30:00")

        # Deferred plan sliding past window_end -> cancelled cleanly without sleeping
        self.now = datetime(2026, 12, 13, 8, 50, 0)
        svc.update_policy({"max_defer_minutes": 60})
        slid = asyncio.run(svc.set_schedule("2026-12-13T08:50:00", "2026-12-13T10:30:00"))
        self.assertTrue(slid["ok"])
        self.now = datetime(2026, 12, 13, 9, 5, 0)  # now past 09:00 window_end
        res_outside = asyncio.run(svc.tick())
        self.assertEqual(res_outside["action"], "plan_cancelled_outside_window")
        self.assertEqual(len(self.backend.sleep_calls), 0)

        # Resume triggers keep_awake_after_resume
        self.now = datetime(2026, 12, 13, 2, 0, 0)
        asyncio.run(svc.set_schedule("2026-12-13T02:00:00", "2026-12-13T10:30:00"))

        def wake_up(_mode):
            self.now = datetime(2026, 12, 13, 10, 30, 5)

        self.backend.on_enter_sleep = wake_up
        res_wake = asyncio.run(svc.tick())
        self.assertEqual(res_wake["action"], "slept_and_resumed")
        self.assertGreaterEqual(self.backend.keep_awake_calls, 1)

    def test_daily_default_schedule_seeds_asks_and_respects_keep_replace_decline(self):
        svc = self._service()
        with self.assertRaises(ValueError):
            svc.update_policy(
                {
                    "enabled": True,
                    "window_start": "01:00",
                    "window_end": "09:00",
                    "default_sleep_time": "12:00",
                }
            )

        # Configure valid default sleep + wake while outside sleep time
        self.now = datetime(2026, 12, 13, 1, 5, 0)
        svc.update_policy(
            {
                "enabled": True,
                "window_start": "01:00",
                "window_end": "09:00",
                "default_sleep_time": "02:30",
                "default_wake_time": "08:00",
            }
        )
        res1 = asyncio.run(svc.tick())
        self.assertEqual(res1["action"], "window_activated")
        self.assertEqual(len(self.window_entries), 1)
        active = svc.store.get_active_plan()
        self.assertIsNotNone(active)
        self.assertEqual(active.source, "default_schedule")
        self.assertEqual(active.sleep_at, "2026-12-13T02:30:00")

        # Updating default_sleep_time replaces unexecuted default_schedule plan
        svc.update_policy({"default_sleep_time": "03:00", "default_wake_time": ""})
        asyncio.run(svc.ensure_default_schedule())
        updated = svc.store.get_active_plan()
        self.assertIsNotNone(updated)
        self.assertEqual(updated.sleep_at, "2026-12-13T03:00:00")
        self.assertIsNone(updated.effective_wake_at)

        # Agent replacing default plan keeps user/agent override instead of re-seeding
        rep = asyncio.run(svc.set_schedule("2026-12-13T03:30:00", "2026-12-13T08:30:00", source="wander"))
        self.assertTrue(rep["ok"])
        self.assertEqual(svc.store.get_active_plan().source, "wander")

        # Declining window cancels active plan and does NOT re-seed in same window
        asyncio.run(svc.decline_current_window(reason="stay_awake"))
        self.assertIsNone(svc.store.get_active_plan())
        seeded_again = asyncio.run(svc.ensure_default_schedule())
        self.assertIsNone(seeded_again)

    def test_expired_max_defer_preserves_last_reason_and_does_not_retrigger_window(self):
        svc = self._service()
        svc.update_policy({"enabled": True, "window_start": "01:00", "window_end": "09:00", "max_defer_minutes": 45})
        self.assertEqual(asyncio.run(svc.tick())["action"], "window_activated")
        self.assertEqual(len(self.window_entries), 1)

        sched = asyncio.run(svc.set_schedule("01:15", "07:30", source="wander"))
        self.assertTrue(sched["ok"])
        plan_id = sched["plan"]["plan_id"]

        self.safety = SafetyCheckResult(allowed=False, reason="active_background_tasks:memory_encode", retry_after_seconds=60)
        self.now = datetime(2026, 12, 13, 1, 16, 0)
        res_def = asyncio.run(svc.tick())
        self.assertEqual(res_def["action"], "deferred")
        self.assertEqual(res_def["reason"], "active_background_tasks:memory_encode")

        self.now = datetime(2026, 12, 13, 2, 10, 0)
        res_exp = asyncio.run(svc.tick())
        self.assertEqual(res_exp["action"], "plan_expired")

        # Next tick remains idle inside same window and never re-triggers on_enter_window
        res_idle = asyncio.run(svc.tick())
        self.assertEqual(res_idle["action"], "idle")
        self.assertEqual(len(self.window_entries), 1)

        conn = svc.store._connect()
        try:
            row = conn.execute("SELECT status, defer_reason FROM power_plans WHERE plan_id = ?", (plan_id,)).fetchone()
        finally:
            conn.close()
        self.assertEqual(row["status"], PlanStatus.CANCELLED.value)
        self.assertEqual(row["defer_reason"], "expired_max_defer:active_background_tasks:memory_encode")

    def test_overdue_idle_reboot_triggers_once_in_window_with_guards(self):
        self.backend.boot_time = self.now - timedelta(days=6)
        idle_guard = SafetyCheckResult(allowed=True)
        flush_calls = []
        svc = self._service(
            idle_reboot_guard_provider=lambda _p: idle_guard,
            pre_sleep_hook=lambda: flush_calls.append(self.now.isoformat()),
        )
        svc.update_policy({
            "enabled": True,
            "window_start": "01:00",
            "window_end": "09:00",
            "periodic_reboot_enabled": True,
            "periodic_reboot_days": 5,
        })

        # Outside window: never triggers overdue idle reboot
        self.now = datetime(2026, 12, 13, 12, 0, 0)
        asyncio.run(svc.tick())
        self.assertEqual(len(self.backend.restart_calls), 0)

        # Activate current window entry first
        self.now = datetime(2026, 12, 13, 1, 5, 0)
        idle_guard = SafetyCheckResult(allowed=False, reason="user_input_active")
        self.assertEqual(asyncio.run(svc.tick())["action"], "window_activated")

        # Inside window, idle guard false -> skipped
        self.now = datetime(2026, 12, 13, 1, 10, 0)
        self.assertEqual(asyncio.run(svc.tick())["action"], "idle")
        self.assertEqual(len(self.backend.restart_calls), 0)

        # Imminent alarm inside 15 minutes -> skipped even when idle
        idle_guard = SafetyCheckResult(allowed=True)
        self.alarms = [ExternalAlarm(alarm_id="a_soon", title="Soon", trigger_at="2026-12-13T01:20:00")]
        self.assertEqual(asyncio.run(svc.tick())["action"], "idle")
        self.assertEqual(len(self.backend.restart_calls), 0)

        # Alarm far away + idle guard allowed -> triggers overdue idle reboot once
        self.alarms = [ExternalAlarm(alarm_id="a_far", title="Morning", trigger_at="2026-12-13T07:30:00")]
        res = asyncio.run(svc.tick())
        self.assertEqual(res["action"], "overdue_idle_reboot_triggered")
        self.assertEqual(len(flush_calls), 1)
        self.assertEqual(len(self.backend.restart_calls), 1)
        self.assertEqual(svc.get_policy().last_real_reboot_at, "2026-12-13T01:10:00")

        latest = self.store.get_latest_session()
        self.assertIsNotNone(latest)
        self.assertEqual(latest.sleep_mode, "reboot")
        self.assertEqual(latest.wake_reason, WakeReason.OVERDUE_IDLE_REBOOT.value)
        self.assertEqual(latest.actual_woke_at, "2026-12-13T01:10:00")
        self.assertTrue(latest.notified)
        self.assertTrue(latest.reboot_triggered)

        # Simulate process boot after restart: no wake sentinel notification and no second reboot
        self.now = datetime(2026, 12, 13, 1, 12, 0)
        self.backend.boot_time = datetime(2026, 12, 13, 1, 11, 0)
        svc2 = self._service(idle_reboot_guard_provider=lambda _p: idle_guard)
        asyncio.run(svc2._recover_on_start())
        self.assertEqual(asyncio.run(svc2.tick())["action"], "idle")
        self.assertEqual(len(self.wake_events), 0)
        self.assertEqual(len(self.backend.restart_calls), 1)

    def test_spurious_hardware_wake_reclassifies_unknown_glitch_and_runs_resume_hook(self):
        events_order = []

        def _hook():
            events_order.append("resume_hook")

        def _on_wake(ev):
            events_order.append(("wake_event", ev.wake_reason))
            self.wake_events.append(ev)

        svc = PowerManagementService(
            self.store,
            backend=self.backend,
            external_alarms_provider=lambda: [],
            busy_guard_provider=lambda _p: SafetyCheckResult(allowed=True),
            on_wake_event=_on_wake,
            on_resume_detected_hook=_hook,
            clock=lambda: self.now,
            enable_wake_monitor=False,
        )
        svc.update_policy({"enabled": True, "window_start": "01:00", "window_end": "09:00", "periodic_reboot_enabled": False})

        sched = asyncio.run(svc.set_schedule("2026-12-13T01:05:00", "2026-12-13T08:30:00"))
        plan_id = sched["plan"]["plan_id"]
        self.backend.recent_wake_source = {
            "classification": "spurious_unknown",
            "pt_wake_source_type": 0,
            "kp566_reasons": [20, 1],
        }
        self.backend.on_enter_sleep = lambda _mode: setattr(self, "now", datetime(2026, 12, 13, 2, 57, 8))
        asyncio.run(svc.tick())

        self.assertEqual(events_order[0], "resume_hook")
        self.assertEqual(events_order[1], ("wake_event", WakeReason.SPURIOUS_HARDWARE_WAKE.value))
        self.assertEqual(self.wake_events[-1].wake_reason, WakeReason.SPURIOUS_HARDWARE_WAKE.value)
        self.assertIn("os_wake_source=unknown_hardware_glitch", self.wake_events[-1].session.wake_detail)
        self.assertEqual(self.store.get_plan(plan_id).status, PlanStatus.INTERRUPTED.value)
        self.assertIn("WindowsPowerMCP_WakeTimer", self.backend.cancelled_timers)

        # Human InputHid early wake stays manual_early_wake
        self.now = datetime(2026, 12, 13, 3, 5, 0)
        asyncio.run(svc.set_schedule("2026-12-13T03:05:00", "2026-12-13T08:30:00"))
        self.backend.recent_wake_source = {
            "classification": "human_input",
            "pt_wake_source_type": 0,
            "kp566_reasons": [20, 32],
        }
        self.backend.on_enter_sleep = lambda _mode: setattr(self, "now", datetime(2026, 12, 13, 4, 20, 0))
        asyncio.run(svc.tick())
        self.assertEqual(self.wake_events[-1].wake_reason, WakeReason.MANUAL_EARLY_WAKE.value)

        self.assertEqual(_classify_os_wake_events(0, [20, 1]), "spurious_unknown")
        self.assertEqual(_classify_os_wake_events(0, [20, 32]), "human_input")
        self.assertEqual(_classify_os_wake_events(8, [20]), "timer")
        self.assertEqual(_classify_os_wake_events(None, []), "unknown")


if __name__ == "__main__":
    unittest.main()
