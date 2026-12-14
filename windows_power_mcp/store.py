"""SQLite persistence for windows-power-mcp."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from .models import PlanStatus, PowerPlan, PowerPolicy, SleepSessionRecord


class PowerStore:
    """Thread-safe SQLite store for power policy, plans, window states, and sleep history."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        self._initialized = False

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    @contextmanager
    def _tx(self):
        with self._lock, closing(self._connect()) as conn:
            with conn:
                yield conn

    def initialize(self) -> None:
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        with self._tx() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS power_policy (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    data_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS power_plans (
                    plan_id TEXT PRIMARY KEY,
                    window_key TEXT NOT NULL,
                    status TEXT NOT NULL,
                    sleep_at TEXT NOT NULL,
                    requested_wake_at TEXT,
                    effective_wake_at TEXT,
                    wake_override_reason TEXT NOT NULL DEFAULT '',
                    wake_override_alarm_id TEXT NOT NULL DEFAULT '',
                    wake_override_alarm_title TEXT NOT NULL DEFAULT '',
                    wake_override_alarm_at TEXT,
                    note TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'agent',
                    defer_reason TEXT NOT NULL DEFAULT '',
                    deferred_until TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_power_plans_status ON power_plans(status, sleep_at);
                CREATE TABLE IF NOT EXISTS sleep_sessions (
                    session_id TEXT PRIMARY KEY,
                    plan_id TEXT NOT NULL,
                    window_key TEXT NOT NULL,
                    sleep_mode TEXT NOT NULL,
                    slept_at TEXT NOT NULL,
                    requested_wake_at TEXT,
                    effective_wake_at TEXT,
                    actual_woke_at TEXT,
                    wake_reason TEXT NOT NULL DEFAULT '',
                    wake_detail TEXT NOT NULL DEFAULT '',
                    alarm_id TEXT NOT NULL DEFAULT '',
                    alarm_title TEXT NOT NULL DEFAULT '',
                    alarm_at TEXT,
                    notified INTEGER NOT NULL DEFAULT 0,
                    reboot_triggered INTEGER NOT NULL DEFAULT 0,
                    in_managed_window_on_wake INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_sleep_sessions_slept_at ON sleep_sessions(slept_at DESC);
                CREATE TABLE IF NOT EXISTS window_states (
                    window_key TEXT PRIMARY KEY,
                    prompted_at TEXT,
                    declined_at TEXT,
                    last_prompt_source TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );
                """
            )
            self._initialized = True

    def _ensure(self) -> None:
        if not self._initialized:
            self.initialize()

    # ── Policy ──────────────────────────────────────────

    def get_policy(self) -> PowerPolicy:
        self._ensure()
        with self._tx() as conn:
            row = conn.execute("SELECT data_json FROM power_policy WHERE id = 1").fetchone()
            if not row:
                return PowerPolicy()
            try:
                return PowerPolicy.from_dict(json.loads(row["data_json"]))
            except (TypeError, ValueError):
                return PowerPolicy()

    def save_policy(self, policy: PowerPolicy, *, updated_at: Optional[str] = None) -> PowerPolicy:
        self._ensure()
        stamp = updated_at or datetime.now().isoformat(timespec="seconds")
        payload = json.dumps(policy.to_dict(), ensure_ascii=False)
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO power_policy (id, data_json, updated_at)
                VALUES (1, ?, ?)
                ON CONFLICT(id) DO UPDATE SET data_json = excluded.data_json, updated_at = excluded.updated_at
                """,
                (payload, stamp),
            )
        return policy

    # ── Plans ───────────────────────────────────────────

    @staticmethod
    def _row_to_plan(row: sqlite3.Row) -> PowerPlan:
        return PowerPlan(
            plan_id=row["plan_id"],
            window_key=row["window_key"],
            status=row["status"],
            sleep_at=row["sleep_at"],
            requested_wake_at=row["requested_wake_at"],
            effective_wake_at=row["effective_wake_at"],
            wake_override_reason=row["wake_override_reason"],
            wake_override_alarm_id=row["wake_override_alarm_id"],
            wake_override_alarm_title=row["wake_override_alarm_title"],
            wake_override_alarm_at=row["wake_override_alarm_at"],
            note=row["note"],
            source=row["source"],
            defer_reason=row["defer_reason"],
            deferred_until=row["deferred_until"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def get_active_plan(self) -> Optional[PowerPlan]:
        self._ensure()
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM power_plans WHERE status IN (?, ?) ORDER BY updated_at DESC LIMIT 1",
                (PlanStatus.SCHEDULED.value, PlanStatus.SLEEPING.value),
            ).fetchone()
            return self._row_to_plan(row) if row else None

    def get_plan(self, plan_id: str) -> Optional[PowerPlan]:
        self._ensure()
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM power_plans WHERE plan_id = ?", (plan_id,)).fetchone()
            return self._row_to_plan(row) if row else None

    def save_plan(self, plan: PowerPlan) -> PowerPlan:
        self._ensure()
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO power_plans (
                    plan_id, window_key, status, sleep_at, requested_wake_at, effective_wake_at,
                    wake_override_reason, wake_override_alarm_id, wake_override_alarm_title, wake_override_alarm_at,
                    note, source, defer_reason, deferred_until, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(plan_id) DO UPDATE SET
                    window_key = excluded.window_key,
                    status = excluded.status,
                    sleep_at = excluded.sleep_at,
                    requested_wake_at = excluded.requested_wake_at,
                    effective_wake_at = excluded.effective_wake_at,
                    wake_override_reason = excluded.wake_override_reason,
                    wake_override_alarm_id = excluded.wake_override_alarm_id,
                    wake_override_alarm_title = excluded.wake_override_alarm_title,
                    wake_override_alarm_at = excluded.wake_override_alarm_at,
                    note = excluded.note,
                    source = excluded.source,
                    defer_reason = excluded.defer_reason,
                    deferred_until = excluded.deferred_until,
                    updated_at = excluded.updated_at
                """,
                (
                    plan.plan_id,
                    plan.window_key,
                    plan.status,
                    plan.sleep_at,
                    plan.requested_wake_at,
                    plan.effective_wake_at,
                    plan.wake_override_reason,
                    plan.wake_override_alarm_id,
                    plan.wake_override_alarm_title,
                    plan.wake_override_alarm_at,
                    plan.note,
                    plan.source,
                    plan.defer_reason,
                    plan.deferred_until,
                    plan.created_at,
                    plan.updated_at,
                ),
            )
        return plan

    def cancel_scheduled_plans(self, *, reason: str = "superseded", updated_at: Optional[str] = None) -> int:
        self._ensure()
        stamp = updated_at or datetime.now().isoformat(timespec="seconds")
        with self._tx() as conn:
            cur = conn.execute(
                """
                UPDATE power_plans
                SET status = ?, defer_reason = ?, updated_at = ?
                WHERE status = ?
                """,
                (PlanStatus.CANCELLED.value, reason, stamp, PlanStatus.SCHEDULED.value),
            )
            return cur.rowcount

    def cancel_default_scheduled_plans(
        self,
        *,
        reason: str = "default_policy_updated",
        updated_at: Optional[str] = None,
    ) -> int:
        self._ensure()
        stamp = updated_at or datetime.now().isoformat(timespec="seconds")
        with self._tx() as conn:
            cur = conn.execute(
                """
                UPDATE power_plans
                SET status = ?, defer_reason = ?, updated_at = ?
                WHERE status = ? AND source = 'default_schedule'
                """,
                (PlanStatus.CANCELLED.value, reason, stamp, PlanStatus.SCHEDULED.value),
            )
            return cur.rowcount

    def has_effective_plan_for_window(self, window_key: str) -> bool:
        self._ensure()
        with self._tx() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM power_plans
                WHERE window_key = ?
                  AND NOT (
                    source = 'default_schedule'
                    AND status = 'cancelled'
                    AND defer_reason IN ('policy_disabled', 'default_policy_updated')
                  )
                LIMIT 1
                """,
                (window_key,),
            ).fetchone()
            return row is not None

    # ── Sleep Sessions ──────────────────────────────────

    @staticmethod
    def _row_to_session(row: sqlite3.Row) -> SleepSessionRecord:
        return SleepSessionRecord(
            session_id=row["session_id"],
            plan_id=row["plan_id"],
            window_key=row["window_key"],
            sleep_mode=row["sleep_mode"],
            slept_at=row["slept_at"],
            requested_wake_at=row["requested_wake_at"],
            effective_wake_at=row["effective_wake_at"],
            actual_woke_at=row["actual_woke_at"],
            wake_reason=row["wake_reason"],
            wake_detail=row["wake_detail"],
            alarm_id=row["alarm_id"],
            alarm_title=row["alarm_title"],
            alarm_at=row["alarm_at"],
            notified=bool(row["notified"]),
            reboot_triggered=bool(row["reboot_triggered"]),
            in_managed_window_on_wake=bool(row["in_managed_window_on_wake"]),
            created_at=row["created_at"],
        )

    def save_session(self, session: SleepSessionRecord) -> SleepSessionRecord:
        self._ensure()
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO sleep_sessions (
                    session_id, plan_id, window_key, sleep_mode, slept_at,
                    requested_wake_at, effective_wake_at, actual_woke_at,
                    wake_reason, wake_detail, alarm_id, alarm_title, alarm_at,
                    notified, reboot_triggered, in_managed_window_on_wake, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    actual_woke_at = excluded.actual_woke_at,
                    wake_reason = excluded.wake_reason,
                    wake_detail = excluded.wake_detail,
                    alarm_id = excluded.alarm_id,
                    alarm_title = excluded.alarm_title,
                    alarm_at = excluded.alarm_at,
                    notified = excluded.notified,
                    reboot_triggered = excluded.reboot_triggered,
                    in_managed_window_on_wake = excluded.in_managed_window_on_wake
                """,
                (
                    session.session_id,
                    session.plan_id,
                    session.window_key,
                    session.sleep_mode,
                    session.slept_at,
                    session.requested_wake_at,
                    session.effective_wake_at,
                    session.actual_woke_at,
                    session.wake_reason,
                    session.wake_detail,
                    session.alarm_id,
                    session.alarm_title,
                    session.alarm_at,
                    int(bool(session.notified)),
                    int(bool(session.reboot_triggered)),
                    int(bool(session.in_managed_window_on_wake)),
                    session.created_at,
                ),
            )
        return session

    def get_open_sleep_session(self) -> Optional[SleepSessionRecord]:
        self._ensure()
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM sleep_sessions WHERE actual_woke_at IS NULL OR actual_woke_at = '' ORDER BY slept_at DESC LIMIT 1"
            ).fetchone()
            return self._row_to_session(row) if row else None

    def get_unnotified_completed_session(self) -> Optional[SleepSessionRecord]:
        self._ensure()
        with self._tx() as conn:
            row = conn.execute(
                """
                SELECT * FROM sleep_sessions
                WHERE actual_woke_at IS NOT NULL AND actual_woke_at != '' AND notified = 0
                ORDER BY actual_woke_at DESC LIMIT 1
                """
            ).fetchone()
            return self._row_to_session(row) if row else None

    def get_latest_session(self) -> Optional[SleepSessionRecord]:
        self._ensure()
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM sleep_sessions ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
            return self._row_to_session(row) if row else None

    def list_sessions(self, limit: int = 30) -> list[SleepSessionRecord]:
        self._ensure()
        bounded = max(1, min(200, int(limit)))
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT * FROM sleep_sessions ORDER BY created_at DESC LIMIT ?",
                (bounded,),
            ).fetchall()
            return [self._row_to_session(row) for row in rows]

    def mark_session_notified(self, session_id: str, notified: bool = True) -> None:
        self._ensure()
        with self._tx() as conn:
            conn.execute(
                "UPDATE sleep_sessions SET notified = ? WHERE session_id = ?",
                (int(bool(notified)), session_id),
            )

    # ── Window States ───────────────────────────────────

    def get_window_state(self, window_key: str) -> dict[str, Any]:
        self._ensure()
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM window_states WHERE window_key = ?",
                (window_key,),
            ).fetchone()
            if not row:
                return {
                    "window_key": window_key,
                    "prompted_at": None,
                    "declined_at": None,
                    "last_prompt_source": "",
                    "updated_at": None,
                }
            return dict(row)

    def mark_window_prompted(self, window_key: str, *, source: str = "window_enter", at: Optional[str] = None) -> None:
        self._ensure()
        stamp = at or datetime.now().isoformat(timespec="seconds")
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO window_states (window_key, prompted_at, declined_at, last_prompt_source, updated_at)
                VALUES (?, ?, NULL, ?, ?)
                ON CONFLICT(window_key) DO UPDATE SET
                    prompted_at = COALESCE(window_states.prompted_at, excluded.prompted_at),
                    last_prompt_source = excluded.last_prompt_source,
                    updated_at = excluded.updated_at
                """,
                (window_key, stamp, source, stamp),
            )

    def mark_window_declined(self, window_key: str, *, at: Optional[str] = None) -> None:
        self._ensure()
        stamp = at or datetime.now().isoformat(timespec="seconds")
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO window_states (window_key, prompted_at, declined_at, last_prompt_source, updated_at)
                VALUES (?, ?, ?, 'declined', ?)
                ON CONFLICT(window_key) DO UPDATE SET
                    prompted_at = COALESCE(window_states.prompted_at, excluded.prompted_at),
                    declined_at = excluded.declined_at,
                    updated_at = excluded.updated_at
                """,
                (window_key, stamp, stamp, stamp),
            )


def new_id(prefix: str = "") -> str:
    token = uuid.uuid4().hex[:16]
    return f"{prefix}_{token}" if prefix else token
