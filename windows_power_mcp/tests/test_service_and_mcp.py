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
from windows_power_mcp.win_backend import FakePowerBackend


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

    def _service(self) -> PowerManagementService:
        return PowerManagementService(
            self.store,
            backend=self.backend,
            external_alarms_provider=lambda: list(self.alarms),
            busy_guard_provider=lambda _p: self.safety,
            on_wake_event=lambda ev: self.wake_events.append(ev),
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

    def test_public_defaults_and_idle_guard(self):
        from unittest.mock import patch
        from windows_power_mcp.server import _check_windows_idle

        policy = self.store.get_policy()
        self.assertFalse(policy.enabled)
        self.assertFalse(policy.periodic_reboot_enabled)
        with patch("windows_power_mcp.server.windows_idle_seconds", return_value=10):
            self.assertFalse(_check_windows_idle(policy).allowed)
        with patch("windows_power_mcp.server.windows_idle_seconds", return_value=181):
            self.assertTrue(_check_windows_idle(policy).allowed)

    def test_standalone_lifespan_executes_due_plan_and_stops(self):
        service = self._service()
        service.update_policy({"enabled": True})
        server = create_server(service)

        async def run():
            result = await service.set_schedule("now", None)
            self.assertTrue(result["ok"])
            async with server._mcp_server.lifespan(server._mcp_server):
                for _ in range(100):
                    if service.get_history() and service.get_history()[0]["actual_woke_at"]:
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(len(self.backend.sleep_calls), 1)
                self.assertEqual(service.get_history()[0]["wake_reason"], WakeReason.MANUAL_NO_WAKE_TIME.value)
            self.assertFalse(service.running)

        asyncio.run(run())

    def test_removed_alarm_is_not_reported_as_wake_source(self):
        service = self._service()
        service.update_policy({"enabled": True})
        self.alarms.append(ExternalAlarm(alarm_id="test", title="Reminder", trigger_at="2026-12-13T06:00:00"))
        result = asyncio.run(service.set_schedule("now", "08:00"))
        self.assertTrue(result["alarm_override"]["applied"])
        self.alarms.clear()
        self.backend.on_enter_sleep = lambda _: setattr(self, "now", self.now.replace(hour=8, minute=0))
        asyncio.run(service.tick())
        session = service.get_history()[0]
        self.assertEqual(session["wake_reason"], WakeReason.SCHEDULED.value)
        self.assertFalse(session["alarm_id"])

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

    def test_mcp_daily_defaults_persist_skip_one_window_and_clear(self):
        async def run():
            service = self._service()
            server = create_server(service)
            _, saved = await server.call_tool("update_power_policy", {
                "enabled": True, "window_start": "23:00", "window_end": "07:00",
                "default_sleep_time": "02:15", "default_wake_time": "08:00",
            })
            self.assertTrue(saved["default_schedule"]["ok"])
            self.assertEqual(service.store.get_active_plan().effective_wake_at, "2026-12-13T08:00:00")
            await server.call_tool("decline_window_sleep", {})
            restored = self._service()
            self.assertIsNone(await restored.ensure_default_schedule())
            self.now += timedelta(days=1)
            next_plan = await restored.ensure_default_schedule()
            self.assertEqual(next_plan["plan"]["sleep_at"], "2026-12-14T02:15:00")
            await server.call_tool("update_power_policy", {"default_sleep_time": ""})
            self.assertIsNone(restored.store.get_active_plan())
            self.assertIsNone(restored.get_policy().default_wake_time)
            self.assertIsNone(await restored.ensure_default_schedule())

        asyncio.run(run())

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


if __name__ == "__main__":
    unittest.main()
