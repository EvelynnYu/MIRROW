"""Unit tests for windows_power_mcp window math, alarm lead wake, and wake classification."""

from __future__ import annotations

from datetime import datetime, timedelta
import unittest

from windows_power_mcp.models import ExternalAlarm, PowerPolicy, WakeReason
from windows_power_mcp.window_math import (
    apply_external_alarms,
    classify_wake,
    has_imminent_alarm,
    is_periodic_reboot_overdue,
    resolve_default_schedule_datetimes,
    resolve_plan_datetimes,
    resolve_window,
    should_trigger_periodic_reboot,
    validate_reschedule_after_alarm,
)


class WindowMathTests(unittest.TestCase):
    def test_same_day_window_boundaries(self):
        in_win, key, start, end = resolve_window(datetime(2026, 12, 13, 2, 15), "01:00", "09:00")
        self.assertTrue(in_win)
        self.assertEqual(key, "2026-12-13T01:00")
        self.assertEqual(start, datetime(2026, 12, 13, 1, 0))
        self.assertEqual(end, datetime(2026, 12, 13, 9, 0))

        before_win, key2, start2, _ = resolve_window(datetime(2026, 12, 13, 0, 50), "01:00", "09:00")
        self.assertFalse(before_win)
        self.assertEqual(key2, "2026-12-13T01:00")
        self.assertEqual(start2, datetime(2026, 12, 13, 1, 0))

        after_win, key3, start3, _ = resolve_window(datetime(2026, 12, 13, 9, 0), "01:00", "09:00")
        self.assertFalse(after_win)
        self.assertEqual(key3, "2026-12-14T01:00")
        self.assertEqual(start3, datetime(2026, 12, 14, 1, 0))

    def test_cross_midnight_window_shares_window_key(self):
        in_before_mid, key_a, start_a, end_a = resolve_window(
            datetime(2026, 12, 12, 23, 40), "23:00", "08:00"
        )
        in_after_mid, key_b, start_b, end_b = resolve_window(
            datetime(2026, 12, 13, 3, 20), "23:00", "08:00"
        )
        self.assertTrue(in_before_mid)
        self.assertTrue(in_after_mid)
        self.assertEqual(key_a, key_b)
        self.assertEqual(key_a, "2026-12-12T23:00")
        self.assertEqual(start_a, datetime(2026, 12, 12, 23, 0))
        self.assertEqual(end_a, datetime(2026, 12, 13, 8, 0))
        self.assertEqual(start_b, start_a)
        self.assertEqual(end_b, end_a)

        outside, key_next, start_next, _ = resolve_window(
            datetime(2026, 12, 13, 10, 0), "23:00", "08:00"
        )
        self.assertFalse(outside)
        self.assertEqual(key_next, "2026-12-13T23:00")
        self.assertEqual(start_next, datetime(2026, 12, 13, 23, 0))

    def test_plan_datetimes_allow_missing_wake_time_and_cross_midnight_hhmm(self):
        now = datetime(2026, 12, 12, 23, 50)
        sleep_dt, wake_dt = resolve_plan_datetimes(now, "01:30", None)
        self.assertEqual(sleep_dt, datetime(2026, 12, 13, 1, 30))
        self.assertIsNone(wake_dt)

        sleep_dt2, wake_dt2 = resolve_plan_datetimes(now, "now", "07:30")
        self.assertEqual(sleep_dt2, now)
        self.assertEqual(wake_dt2, datetime(2026, 12, 13, 7, 30))

        with self.assertRaises(ValueError):
            resolve_plan_datetimes(datetime(2026, 12, 13, 2, 0), "01:00", "07:00")

    def test_apply_external_alarms_pulls_wake_5_minutes_earlier(self):
        sleep_dt = datetime(2026, 12, 13, 2, 0)
        req_wake = datetime(2026, 12, 13, 8, 30)
        alarms = [
            ExternalAlarm(alarm_id="a2", title="Morning Tea", trigger_at="2026-12-13T07:30:00"),
            ExternalAlarm(alarm_id="a1", title="Take Medicine", trigger_at="2026-12-13T06:00:00"),
        ]
        res = apply_external_alarms(sleep_dt, req_wake, alarms, lead_minutes=5)
        self.assertEqual(res["effective_wake_at"], datetime(2026, 12, 13, 5, 55))
        self.assertEqual(res["override_reason"], WakeReason.ALARM_EARLY_WAKE.value)
        self.assertEqual(res["alarm"].alarm_id, "a1")

    def test_apply_external_alarms_also_protects_when_no_wake_time_set(self):
        sleep_dt = datetime(2026, 12, 13, 2, 0)
        alarms = [ExternalAlarm(alarm_id="a1", title="Wake Alarm", trigger_at="2026-12-13T06:30:00")]
        res = apply_external_alarms(sleep_dt, None, alarms, lead_minutes=5)
        self.assertEqual(res["effective_wake_at"], datetime(2026, 12, 13, 6, 25))
        self.assertEqual(res["override_reason"], WakeReason.ALARM_EARLY_WAKE.value)

    def test_validate_reschedule_blocks_sleep_right_before_pending_alarm(self):
        now = datetime(2026, 12, 13, 5, 55)
        alarms = [ExternalAlarm(alarm_id="a1", title="Morning Alarm", trigger_at="2026-12-13T06:00:00")]
        conflict = validate_reschedule_after_alarm(now, datetime(2026, 12, 13, 5, 57), alarms, lead_minutes=5)
        self.assertIsNotNone(conflict)
        self.assertEqual(conflict.alarm_id, "a1")

        ok = validate_reschedule_after_alarm(now, datetime(2026, 12, 13, 6, 10), alarms, lead_minutes=5)
        self.assertIsNone(ok)

    def test_classify_wake_four_cases(self):
        self.assertEqual(
            classify_wake("2026-12-13T08:00:00", "2026-12-13T08:00:00", "", "2026-12-13T08:00:15"),
            WakeReason.SCHEDULED.value,
        )
        self.assertEqual(
            classify_wake(
                "2026-12-13T08:30:00",
                "2026-12-13T05:55:00",
                WakeReason.ALARM_EARLY_WAKE.value,
                "2026-12-13T05:55:10",
            ),
            WakeReason.ALARM_EARLY_WAKE.value,
        )
        self.assertEqual(
            classify_wake("2026-12-13T08:30:00", "2026-12-13T08:30:00", "", "2026-12-13T07:10:00"),
            WakeReason.MANUAL_EARLY_WAKE.value,
        )
        self.assertEqual(
            classify_wake(None, None, "", "2026-12-13T07:30:00"),
            WakeReason.MANUAL_NO_WAKE_TIME.value,
        )

    def test_periodic_reboot_only_on_scheduled_wake_past_cadence(self):
        now = datetime(2026, 12, 13, 8, 0)
        policy = PowerPolicy(
            enabled=True,
            periodic_reboot_enabled=True,
            periodic_reboot_days=5,
            last_real_reboot_at=(now - timedelta(days=5, minutes=1)).isoformat(),
        )
        self.assertTrue(should_trigger_periodic_reboot(policy, now, WakeReason.SCHEDULED.value))
        self.assertFalse(should_trigger_periodic_reboot(policy, now, WakeReason.MANUAL_EARLY_WAKE.value))
        self.assertFalse(should_trigger_periodic_reboot(policy, now, WakeReason.ALARM_EARLY_WAKE.value))

        policy.last_real_reboot_at = (now - timedelta(days=3)).isoformat()
        self.assertFalse(should_trigger_periodic_reboot(policy, now, WakeReason.SCHEDULED.value))

    def test_resolve_default_schedule_datetimes_same_day_cross_midnight_and_bounds(self):
        # Same-day window
        s1, w1 = resolve_default_schedule_datetimes(
            datetime(2026, 12, 13, 0, 0),
            datetime(2026, 12, 13, 7, 30),
            "02:00",
            "08:30",
        )
        self.assertEqual(s1, datetime(2026, 12, 13, 2, 0))
        self.assertEqual(w1, datetime(2026, 12, 13, 8, 30))

        # Cross-midnight window: sleep before midnight vs after midnight, and wake_at=None
        s2, w2 = resolve_default_schedule_datetimes(
            datetime(2026, 12, 13, 23, 0),
            datetime(2026, 12, 14, 8, 0),
            "23:30",
            None,
        )
        self.assertEqual(s2, datetime(2026, 12, 13, 23, 30))
        self.assertIsNone(w2)

        s3, w3 = resolve_default_schedule_datetimes(
            datetime(2026, 12, 13, 23, 0),
            datetime(2026, 12, 14, 8, 0),
            "01:15",
            "07:45",
        )
        self.assertEqual(s3, datetime(2026, 12, 14, 1, 15))
        self.assertEqual(w3, datetime(2026, 12, 14, 7, 45))

        with self.assertRaises(ValueError):
            resolve_default_schedule_datetimes(
                datetime(2026, 12, 13, 1, 0),
                datetime(2026, 12, 13, 7, 30),
                "12:00",
                "14:00",
            )

    def test_is_periodic_reboot_overdue_and_has_imminent_alarm(self):
        now = datetime(2026, 12, 20, 1, 30)
        boot_old = now - timedelta(days=6)
        policy = PowerPolicy(enabled=True, periodic_reboot_enabled=False, periodic_reboot_days=5)
        self.assertFalse(is_periodic_reboot_overdue(policy, now, system_boot_time=boot_old))

        policy.periodic_reboot_enabled = True
        self.assertTrue(is_periodic_reboot_overdue(policy, now, system_boot_time=boot_old))
        self.assertFalse(is_periodic_reboot_overdue(policy, now, system_boot_time=now - timedelta(days=4, hours=23)))

        policy.last_real_reboot_at = (now - timedelta(days=2)).isoformat()
        self.assertFalse(is_periodic_reboot_overdue(policy, now, system_boot_time=boot_old))

        policy.last_real_reboot_at = (now - timedelta(days=5, minutes=1)).isoformat()
        self.assertTrue(is_periodic_reboot_overdue(policy, now, system_boot_time=now))

        alarms = [
            ExternalAlarm(alarm_id="past", title="Past", trigger_at=(now - timedelta(minutes=1)).isoformat()),
            ExternalAlarm(alarm_id="later", title="Later", trigger_at=(now + timedelta(minutes=20)).isoformat()),
            ExternalAlarm(alarm_id="soon", title="Soon", trigger_at=(now + timedelta(minutes=10)).isoformat()),
        ]
        imminent = has_imminent_alarm(now, alarms, horizon_minutes=15)
        self.assertIsNotNone(imminent)
        self.assertEqual(imminent.alarm_id, "soon")
        self.assertIsNone(has_imminent_alarm(now, [alarms[0], alarms[1]], horizon_minutes=15))


if __name__ == "__main__":
    unittest.main()
