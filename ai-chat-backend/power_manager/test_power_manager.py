"""Integration tests for MIRROW power_manager (Wander, Sentinel, Alarms, API)."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from affect.service import AffectService
from affect.store import AffectStore
from silicon_perception.analysis.sentinel_summarizer import SentinelSummarizer
from silicon_perception.push_generation import generate_sentinel_push
from task_scheduler.models import ScheduledTask
from wander_manager.admission import filter_allowed
from wander_manager.event_types import EventType
from wander_manager.flash_structured import FlashJsonResult
from wander_manager.node_execution_adapter import NodeExecutionAdapter, NodeExecutionStatus
from wander_manager.plan_decision_adapter import PlanDecisionAdapter, RuntimeContext
from wander_manager.runtime_controller import WanderRuntimeController
from wander_manager.runtime_decision_adapters import DecisionContext, NodeReviewAdapter, SettlementAdapter
from wander_manager.runtime_runner import RuntimeContextBundle, WanderRuntimeRunner
from wander_manager.runtime_store import WanderRuntimeStore
from wander_manager.self_reflection_adapter import SelfReflectionAdapter, SelfReflectionContext
from wander_manager.wish_commit_adapter import WishCommitAdapter
from wander_manager.wish_store import WishStore
from windows_power_mcp.models import SleepSessionRecord, WakeEvent, WakeReason
from windows_power_mcp.service import PowerManagementService
from windows_power_mcp.store import PowerStore
from windows_power_mcp.win_backend import FakePowerBackend

from power_manager import bridge
from power_manager.alarms import collect_upcoming_alarms
from power_manager.router import router as power_router
from power_manager.sentinel_integration import (
    apply_sentinel_schedule_action,
    build_power_wake_context,
)
from power_manager.wander_integration import execute_power_schedule_node


async def _fake_builder(_recipe, **kwargs):
    block = kwargs["wander_runtime_text"]
    return type(
        "Built",
        (),
        {
            "system_content": f"{kwargs.get('persona', '')}\n{block}",
            "sections": {"wander_runtime": {"text": block}},
        },
    )()


class _KeywordHandler:
    async def fetch_one_expansion(self, **_kwargs):
        return {"keyword": "节律", "expansion": "先完成当下的事再进入休息。"}


class _HandlerFactory:
    def get_handler(self, event_type):
        if event_type == EventType.KEYWORD_EXPANSION:
            return _KeywordHandler()
        raise AssertionError(f"unexpected event: {event_type}")


class PowerManagerIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.now = datetime(2026, 12, 13, 1, 0, 0)
        self.backend = FakePowerBackend(boot_time=self.now - timedelta(days=1))
        self.power_store = PowerStore(root / "power.db")
        self.power_store.initialize()
        self.power_svc = PowerManagementService(
            self.power_store,
            backend=self.backend,
            clock=lambda: self.now,
            enable_wake_monitor=False,
        )

        self.runtime_store = WanderRuntimeStore(root / "runtime.db")
        self.runtime_store.initialize()
        self.affect_service = AffectService(AffectStore(root / "affect.db"))
        self.wishes = WishStore(str(root / "wishes.db"))
        self.controller = WanderRuntimeController(self.runtime_store, clock=lambda: self.now, max_open_nodes=2)

    def tearDown(self):
        bridge._service = None
        self.tmp.cleanup()

    def _runner(self) -> WanderRuntimeRunner:
        async def _plan_llm(**_kwargs):
            return FlashJsonResult(
                parsed={
                    "horizon_min": 15,
                    "activities": [{"event_type": "keyword_expansion", "goal": {"mode": "open_ended", "value": None}}],
                },
                status="ok",
                model="fake-plan",
            )

        async def _review_llm(**_kwargs):
            return FlashJsonResult(
                parsed={"reflection": "写完了这一段。", "continue_activity": False, "abort_reason": "自然结束"},
                status="ok",
                model="fake-review",
            )

        async def _settlement_llm(**_kwargs):
            return FlashJsonResult(
                parsed={"summary": "完成了一次随笔。", "share": False, "continue_next": False},
                status="ok",
                model="fake-settle",
            )

        async def _context():
            return RuntimeContextBundle(
                plan=RuntimeContext(persona="AI", session_id="main"),
                decision=DecisionContext(persona="AI", session_id="main"),
                self_reflection=SelfReflectionContext(persona="AI", session_id="main"),
            )

        return WanderRuntimeRunner(
            store=self.runtime_store,
            controller=self.controller,
            planner=PlanDecisionAdapter(
                self.runtime_store,
                _plan_llm,
                _fake_builder,
                allowed_event_types={EventType.KEYWORD_EXPANSION, EventType.POWER_SCHEDULE},
                max_activities=1,
            ),
            executor=NodeExecutionAdapter(self.runtime_store, _HandlerFactory()),
            reviewer=NodeReviewAdapter(self.runtime_store, _review_llm, _fake_builder),
            settlement=SettlementAdapter(self.runtime_store, _settlement_llm, _fake_builder),
            self_reflection=SelfReflectionAdapter(self.runtime_store, _review_llm, _fake_builder),
            wish_commit=WishCommitAdapter(self.runtime_store, self.wishes),
            context_provider=_context,
            affect_service=self.affect_service,
            clock=lambda: self.now,
            default_interval_seconds=900,
        )

    def test_admission_only_allows_power_schedule_when_enabled_and_inside_window(self):
        with patch.object(bridge, "_service", self.power_svc):
            self.assertNotIn(EventType.POWER_SCHEDULE, filter_allowed({EventType.POWER_SCHEDULE, EventType.KEYWORD_EXPANSION}))
            self.power_svc.update_policy({"enabled": True, "window_start": "01:00", "window_end": "09:00"})
            self.assertIn(EventType.POWER_SCHEDULE, filter_allowed({EventType.POWER_SCHEDULE, EventType.KEYWORD_EXPANSION}))

            self.now = datetime(2026, 12, 13, 12, 0, 0)
            self.assertNotIn(EventType.POWER_SCHEDULE, filter_allowed({EventType.POWER_SCHEDULE, EventType.KEYWORD_EXPANSION}))

    def test_window_entry_activates_when_idle_and_defers_when_activity_running(self):
        runner = self._runner()
        self.power_svc.update_policy({"enabled": True, "window_start": "01:00", "window_end": "09:00"})

        with (
            patch.object(bridge, "_service", self.power_svc),
            patch("shared_state.should_suppress_proactive", lambda: False),
            patch("music_system.context.quiet_active", lambda: False),
            patch("context_builder.active_day_scene_context.read_active_day_scene_material", AsyncMock(return_value={"boxes": []})),
            patch("wander_manager.activity_opportunities.facts", lambda _store: {}),
        ):
            act = asyncio.run(runner.request_power_schedule_activation("2026-12-13T01:00"))
            self.assertEqual(act["status"], "activated_now")

            async def _fake_exec(_activity, _ctx):
                from wander_manager.node_execution_adapter import NodeExecutionResult
                return NodeExecutionResult(NodeExecutionStatus.SUCCEEDED, summary="完成托管规划")

            with patch("power_manager.wander_integration.execute_power_schedule_node", _fake_exec):
                res = asyncio.run(runner.tick(only_run_id=act["run_id"]))
                self.assertIn(res.action, {"idle", "scheduled_wait", "invitation_finished"})
                run_row = self.runtime_store.get_run(act["run_id"])
                self.assertEqual(run_row["state"], "completed")

            self.runtime_store.clear_scheduler_wake("main")
            with patch.object(runner, "_start_node", new=AsyncMock(return_value=None)):
                from wander_manager.plan_decision_adapter import ActivitySpec, PlanDecision
                from wander_manager.runtime_models import GoalMode, WanderRun
                r2 = WanderRun(session_id="main")
                self.controller.apply_plan(
                    r2,
                    PlanDecision((ActivitySpec(EventType.KEYWORD_EXPANSION, GoalMode.OPEN_ENDED, None),), 15, {}, "estimate"),
                )
            queued = asyncio.run(runner.request_power_schedule_activation("2026-12-13T01:00"))
            self.assertEqual(queued["status"], "queued_after_active_activity")
            self.assertEqual(runner._pending_power_window_key, "2026-12-13T01:00")

            with patch("power_manager.wander_integration.execute_power_schedule_node", _fake_exec):
                asyncio.run(runner.tick())
                self.assertIsNone(runner._pending_power_window_key)
                r2_acts = self.runtime_store.list_activities(r2.run_id)
                self.assertEqual(r2_acts[0]["state"], "completed")
                with self.runtime_store._connection() as conn:
                    rows = conn.execute(
                        "SELECT activity_type, state FROM wander_activities ORDER BY rowid ASC"
                    ).fetchall()
                pairs = [(row["activity_type"], row["state"]) for row in rows]
                self.assertEqual(
                    pairs,
                    [
                        (EventType.POWER_SCHEDULE.value, "completed"),
                        (EventType.KEYWORD_EXPANSION.value, "completed"),
                        (EventType.POWER_SCHEDULE.value, "completed"),
                    ],
                )

    def test_wander_power_schedule_node_handles_alarm_and_manual_wake(self):
        self.power_svc.update_policy({"enabled": True, "window_start": "01:00", "window_end": "09:00", "alarm_lead_minutes": 5})
        from windows_power_mcp.models import ExternalAlarm
        self.power_svc.external_alarms_provider = lambda: [
            ExternalAlarm(alarm_id="a1", title="早起喝水", trigger_at="2026-12-13T06:00:00")
        ]

        async def _llm_with_wake(**_kwargs):
            return FlashJsonResult(
                parsed={"action": "schedule", "sleep_at": "02:00", "wake_at": "08:30", "reason": "今晚早点休息"},
                status="ok",
                model="fake",
            )

        res1 = asyncio.run(
            execute_power_schedule_node(
                {"activity_id": "act1"},
                DecisionContext(persona="AI", session_id="main"),
                service=self.power_svc,
                llm_caller=_llm_with_wake,
                context_builder=_fake_builder,
            )
        )
        self.assertEqual(res1.status, NodeExecutionStatus.SUCCEEDED)
        self.assertEqual(res1.payload["plan"]["effective_wake_at"], "2026-12-13T05:55:00")
        self.assertIn("早起喝水", res1.summary)

        async def _llm_no_wake(**_kwargs):
            return FlashJsonResult(
                parsed={"action": "schedule", "sleep_at": "02:30", "wake_at": None, "reason": "等伙伴自己醒"},
                status="ok",
                model="fake",
            )

        self.power_svc.external_alarms_provider = lambda: []
        res2 = asyncio.run(
            execute_power_schedule_node(
                {"activity_id": "act2"},
                DecisionContext(persona="AI", session_id="main"),
                service=self.power_svc,
                llm_caller=_llm_no_wake,
                context_builder=_fake_builder,
            )
        )
        self.assertEqual(res2.status, NodeExecutionStatus.SUCCEEDED)
        self.assertIsNone(res2.payload["plan"]["requested_wake_at"])
        self.assertIn("未设置自动起床时间", res2.summary)

    def test_sentinel_wake_contexts_decisions_and_memory_recall(self):
        self.power_svc.update_policy({"enabled": True, "window_start": "01:00", "window_end": "09:00"})
        for wake_reason, expected_tid in (
            (WakeReason.SCHEDULED.value, "pc_power_woke_scheduled"),
            (WakeReason.ALARM_EARLY_WAKE.value, "pc_power_woke_alarm"),
            (WakeReason.MANUAL_EARLY_WAKE.value, "pc_power_woke_early"),
            (WakeReason.MANUAL_NO_WAKE_TIME.value, "pc_power_woke_manual"),
        ):
            ev = WakeEvent(
                session=SleepSessionRecord(
                    session_id="s1",
                    plan_id="p1",
                    window_key="2026-12-13T01:00",
                    sleep_mode="sleep",
                    slept_at="2026-12-13T02:00:00",
                    requested_wake_at=None if wake_reason == WakeReason.MANUAL_NO_WAKE_TIME.value else "2026-12-13T08:30:00",
                    effective_wake_at="2026-12-13T05:55:00" if wake_reason == WakeReason.ALARM_EARLY_WAKE.value else "2026-12-13T08:30:00",
                    actual_woke_at="2026-12-13T05:55:05",
                    wake_reason=wake_reason,
                    alarm_title="吃药闹钟" if wake_reason == WakeReason.ALARM_EARLY_WAKE.value else "",
                    alarm_at="2026-12-13T06:00:00" if wake_reason == WakeReason.ALARM_EARLY_WAKE.value else None,
                ),
                plan=None,
                wake_reason=wake_reason,
                in_managed_window=True,
                next_window_end="2026-12-13T09:00:00",
                upcoming_alarms=[],
            )
            tid, ctx, query = build_power_wake_context(ev)
            self.assertEqual(tid, expected_tid)
            self.assertIn("power_schedule_action", ctx)
            self.assertIn("电脑唤醒", query)

        prompts = []

        async def _fake_flash(prompt):
            prompts.append(prompt)
            return json.dumps(
                {
                    "observation": "人类伙伴在设定起床时间之前提前开机了，现在仍在托管窗口内。",
                    "should_push": False,
                    "push_motivation": "伙伴刚开机，先安静陪着不打扰。",
                    "history_evidence": [],
                    "power_schedule_action": {
                        "action": "schedule",
                        "sleep_at": "05:57",
                        "wake_at": "08:00",
                        "reason": "还想多睡会",
                    },
                },
                ensure_ascii=False,
            )

        from windows_power_mcp.models import ExternalAlarm
        self.now = datetime(2026, 12, 13, 5, 55, 0)
        self.power_svc.external_alarms_provider = lambda: [
            ExternalAlarm(alarm_id="a1", title="早安闹钟", trigger_at="2026-12-13T06:00:00")
        ]
        summarizer = SentinelSummarizer(flash_llm_func=_fake_flash)
        from silicon_perception.analysis.anomaly_detector import DataSnapshot
        with (
            patch("silicon_perception.recording.health_store.get_store", return_value=SimpleNamespace(get_today_weather=lambda: None, get_sleep_detail=lambda: None)),
            patch("miband.context.facts", return_value=""),
            patch("silicon_perception.analysis.sentinel_summarizer.neuron_trace"),
        ):
            asyncio.run(
                summarizer.update(
                    DataSnapshot(),
                    [],
                    {},
                    600,
                    triggers=["pc_power_woke_alarm"],
                    power_wake_context="[电脑电源苏醒事实]\n闹钟提前唤醒",
                )
            )
        dec = summarizer.get_decision()
        self.assertFalse(dec.should_push)
        self.assertIsNotNone(dec.power_schedule_action)

        res_bad = asyncio.run(apply_sentinel_schedule_action(dec.power_schedule_action, service=self.power_svc))
        self.assertFalse(res_bad["ok"])
        self.assertEqual(res_bad["error"], "pending_alarm_before_sleep")

        res_good = asyncio.run(
            apply_sentinel_schedule_action(
                {"action": "schedule", "sleep_at": "06:15", "wake_at": "08:30", "reason": "闹钟后继续休息"},
                service=self.power_svc,
            )
        )
        self.assertTrue(res_good["ok"])

        captured_messages = []

        async def _fake_second_flash(msgs):
            captured_messages.append(msgs)
            return {"content": "早呀，刚被闹钟提前叫醒啦。"}

        with (
            patch("context_builder.ContextBuilder.build", new=AsyncMock(return_value=SimpleNamespace(system_content="SYS", dynamic_content="", dynamic_messages=[], tail_messages=[], context_messages=[], formatted_messages=[]))),
            patch("context_builder.assembly.assemble_context_result", return_value=[{"role": "system", "content": "SYS"}]),
            patch("memory_v2.context_shadow.memory_v2_context_mode", return_value="enabled"),
            patch("memory_v2.context_shadow.recall_context_from_environment", return_value=({"status": "recalled"}, "昨天约定六点吃药")) as recall_mock,
            patch("proactive_band_touch.output_instruction", return_value=""),
            patch("proactive_checkup.output_instruction", return_value=""),
            patch("proactive_checkup.split_output", return_value=("早呀，刚被闹钟提前叫醒啦。", None, None, "")),
        ):
            pushed = asyncio.run(
                generate_sentinel_push(
                    {
                        "observation": "闹钟提前叫醒了电脑",
                        "should_push": True,
                        "push_motivation": "想提醒伙伴吃药",
                        "power_wake_context": "[电脑电源苏醒事实]\n闹钟《吃药》",
                        "power_wake_memory_query": "电脑唤醒 吃药",
                    },
                    persona="AI",
                    mood="",
                    session_id="main",
                    call_flash=_fake_second_flash,
                )
            )
            recall_mock.assert_called_once()
        self.assertEqual(pushed["content"], "早呀，刚被闹钟提前叫醒啦。")
        flat_text = "\n".join(m["content"] for m in captured_messages[0])
        self.assertIn("昨天约定六点吃药", flat_text)
        self.assertIn("[电脑电源苏醒事实]", flat_text)

    def test_collect_upcoming_alarms_handles_datetime_and_cron_skip_once(self):
        now = datetime(2026, 12, 13, 1, 0, 0)
        tasks = [
            ScheduledTask(
                id="t1",
                title="一次闹钟",
                trigger_type="datetime",
                trigger_config={"datetime": "2026-12-13T06:00:00"},
                alarm_enabled=True,
                created_at="2026-12-12T20:00:00",
                updated_at="2026-12-12T20:00:00",
            ),
            ScheduledTask(
                id="t2",
                title="每日早安",
                trigger_type="cron",
                trigger_config={"cron": "30 7 * * *"},
                skip_occurrence="2026-12-13T07:30",
                created_at="2026-12-12T20:00:00",
                updated_at="2026-12-12T20:00:00",
            ),
        ]
        alarms = collect_upcoming_alarms(tasks, now=now, horizon_hours=24)
        self.assertEqual([a.alarm_id for a in alarms], ["t1"])
        self.assertEqual(alarms[0].trigger_at, "2026-12-13T06:00:00")

    def test_fastapi_router_endpoints(self):
        app = FastAPI()
        app.include_router(power_router)
        client = TestClient(app)

        with patch("power_manager.router.get_power_manager", return_value=self.power_svc):
            st = client.get("/api/power-management/status")
            self.assertEqual(st.status_code, 200)
            self.assertFalse(st.json()["policy"]["enabled"])

            upd = client.put(
                "/api/power-management/policy",
                json={"enabled": True, "window_start": "01:00", "window_end": "09:00", "sleep_mode": "sleep"},
            )
            self.assertEqual(upd.status_code, 200)
            self.assertTrue(upd.json()["policy"]["enabled"])

            sched = client.post(
                "/api/power-management/schedule",
                json={"sleep_at": "2026-12-13T02:00:00", "wake_at": None, "note": "ui test"},
            )
            self.assertEqual(sched.status_code, 200)
            self.assertIsNone(sched.json()["plan"]["effective_wake_at"])

            hist = client.get("/api/power-management/history")
            self.assertEqual(hist.status_code, 200)
            self.assertEqual(hist.json()["items"], [])

            cancelled = client.delete("/api/power-management/schedule")
            self.assertEqual(cancelled.status_code, 200)
            self.assertEqual(cancelled.json()["cancelled_count"], 1)

    def test_power_schedule_envelope_projection_and_lock_guard(self):
        from api_sources.runner import envelope_error
        from wander_manager.plan_decision_adapter import ActivitySpec, PlanDecision
        from wander_manager.runtime_models import GoalMode, WanderRun
        from wander_manager.runtime_share_adapter import RuntimeShareAdapter

        for payload in (
            {"action": "schedule", "sleep_at": "11:51", "wake_at": "11:56", "reason": "短睡测试"},
            {"action": "schedule", "sleep_at": "23:30", "wake_at": None, "reason": "不设起床"},
            {"action": "cancel", "reason": "取消"},
            {"action": "decline", "reason": "今晚先不睡"},
            {"action": "keep", "reason": "维持不变"},
        ):
            self.assertIsNone(envelope_error("wander_power_schedule", payload))

        self.assertEqual(envelope_error("wander_power_schedule", {}), "invalid_power_schedule_envelope")
        self.assertEqual(envelope_error("wander_power_schedule", {"action": "schedule"}), "invalid_power_schedule_envelope")
        self.assertEqual(envelope_error("wander_power_schedule", {"action": "unknown"}), "invalid_power_schedule_envelope")

        calls = RuntimeShareAdapter._tool_calls(
            EventType.POWER_SCHEDULE,
            {"activity_type": EventType.POWER_SCHEDULE.value, "state": "completed", "summary": "已安排睡眠"},
            [{"state": "completed", "execution_status": "succeeded", "source_payload": {}}],
        )
        self.assertEqual(calls[0]["tool"], "⚡ 电源托管计划")
        self.assertEqual(calls[0]["status"], "success")

        runner = self._runner()
        run = WanderRun(session_id="main", trigger_reason="power_window_enter")
        self.controller.apply_plan(
            run,
            PlanDecision((ActivitySpec(EventType.POWER_SCHEDULE, GoalMode.SINGLE, 1),), 10, {}, "deadline"),
        )

        async def _probe_locked():
            await runner._tick_lock.acquire()
            try:
                return await asyncio.wait_for(
                    runner.request_power_schedule_activation("2026-12-13T00:00"),
                    timeout=0.5,
                )
            finally:
                runner._tick_lock.release()

        res = asyncio.run(_probe_locked())
        self.assertEqual(res["status"], "already_active")
        self.assertEqual(res["run_id"], run.run_id)

    def test_sleep_safety_uses_system_input_idle_when_raw_input_stale(self):
        from power_manager.guards import check_sleep_safety, current_input_idle_seconds
        from silicon_perception.collection.raw_input_origin import InputOriginSnapshot
        from windows_power_mcp.models import PowerPolicy

        stale_raw = InputOriginSnapshot(
            physical_input_idle=1800.0,
            remote_input_idle=None,
            available=True,
            startup_complete=True,
            last_origin=None,
        )
        fake_tracker = SimpleNamespace(snapshot=lambda: stale_raw)
        with (
            patch("silicon_perception.collection.raw_input_origin.get_input_origin_tracker", return_value=fake_tracker),
            patch("silicon_perception.collection.input_idle.get_system_input_idle_seconds", return_value=None),
            patch("windows_power_mcp.win_backend.windows_idle_seconds", return_value=1.2),
        ):
            self.assertEqual(current_input_idle_seconds(), 1.2)
            safety = check_sleep_safety(PowerPolicy(safety_idle_seconds=300))
            self.assertFalse(safety.allowed)
            self.assertIn("user_input_active", safety.reason)

    def test_default_schedule_prompt_injection_and_router_fields(self):
        self.now = datetime(2026, 12, 13, 1, 5, 0)
        self.power_svc.update_policy({"enabled": True, "window_start": "01:00", "window_end": "09:00"})
        captured_no_default = []

        async def _llm_capture_keep(**kwargs):
            captured_no_default.append(kwargs["messages"])
            return FlashJsonResult(parsed={"action": "keep", "reason": "维持"}, status="ok", model="fake")

        asyncio.run(
            execute_power_schedule_node(
                {"activity_id": "act_blank"},
                DecisionContext(persona="AI", session_id="main"),
                service=self.power_svc,
                llm_caller=_llm_capture_keep,
                context_builder=_fake_builder,
            )
        )
        text_no_default = "\n".join(m["content"] for m in captured_no_default[0])
        self.assertIn("这是当前托管窗口内的电脑电源托管规划", text_no_default)
        self.assertNotIn("每日默认休息计划", text_no_default)

        app = FastAPI()
        app.include_router(power_router)
        client = TestClient(app)
        with patch("power_manager.router.get_power_manager", return_value=self.power_svc):
            upd = client.put(
                "/api/power-management/policy",
                json={
                    "enabled": True,
                    "window_start": "01:00",
                    "window_end": "09:00",
                    "default_sleep_time": "02:00",
                    "default_wake_time": "08:00",
                },
            )
            self.assertEqual(upd.status_code, 200)
            self.assertEqual(upd.json()["policy"]["default_sleep_time"], "02:00")
            self.assertEqual(upd.json()["policy"]["default_wake_time"], "08:00")
            st = client.get("/api/power-management/status").json()
            self.assertEqual(st["active_plan"]["source"], "default_schedule")

        captured_default = []

        async def _llm_default_keep(**kwargs):
            captured_default.append(kwargs["messages"])
            return FlashJsonResult(parsed={"action": "keep", "reason": "按默认休息"}, status="ok", model="fake")

        res_keep = asyncio.run(
            execute_power_schedule_node(
                {"activity_id": "act_def"},
                DecisionContext(persona="AI", session_id="main"),
                service=self.power_svc,
                llm_caller=_llm_default_keep,
                context_builder=_fake_builder,
            )
        )
        self.assertEqual(res_keep.status, NodeExecutionStatus.SUCCEEDED)
        text_default = "\n".join(m["content"] for m in captured_default[0])
        self.assertIn("今晚的休眠计划是02:00 入睡、08:00 唤醒（每日默认休息计划），确认是否需要更新？", text_default)
        self.assertEqual(self.power_svc.store.get_active_plan().source, "default_schedule")

        with patch("power_manager.router.get_power_manager", return_value=self.power_svc):
            clr = client.put(
                "/api/power-management/policy",
                json={"default_sleep_time": "", "default_wake_time": ""},
            )
            self.assertEqual(clr.status_code, 200)
            self.assertIsNone(clr.json()["policy"]["default_sleep_time"])
            self.assertIsNone(self.power_svc.store.get_active_plan())

    def test_sleep_safety_ignores_terminal_background_tasks_and_allows_wander_sleep(self):
        from power_manager.guards import check_sleep_safety
        from windows_power_mcp.models import PowerPolicy

        policy = PowerPolicy(safety_idle_seconds=180)
        terminal_tasks = {
            "unified_analysis": {"status": "completed", "label": "日整理"},
            "diary_backfill": {"status": "error", "label": "补全"},
            "cached_brief": {"status": "cached", "label": "简版"},
        }
        with (
            patch("power_manager.guards.current_input_idle_seconds", return_value=600.0),
            patch("shared_state.get_pending_tasks", return_value=terminal_tasks),
            patch("shared_state.get_last_private_chat_time", return_value=None),
            patch("shared_state.get_wander_manager", return_value=None),
        ):
            self.assertTrue(check_sleep_safety(policy).allowed)

        running_tasks = {
            **terminal_tasks,
            "memory_v2_online_ingest": {"status": "running", "label": "记忆编码"},
        }
        with (
            patch("power_manager.guards.current_input_idle_seconds", return_value=600.0),
            patch("shared_state.get_pending_tasks", return_value=running_tasks),
            patch("shared_state.get_last_private_chat_time", return_value=None),
            patch("shared_state.get_wander_manager", return_value=None),
        ):
            res_busy = check_sleep_safety(policy)
            self.assertFalse(res_busy.allowed)
            self.assertIn("active_background_tasks:记忆编码", res_busy.reason)

        from wander_manager.plan_decision_adapter import ActivitySpec, PlanDecision
        from wander_manager.runtime_models import GoalMode, WanderRun

        sleep_run = WanderRun(session_id="main")
        self.controller.apply_plan(
            sleep_run,
            PlanDecision((ActivitySpec(EventType.SLEEP, GoalMode.DURATION, 120),), 120, {}, "deadline"),
        )
        fake_wm = SimpleNamespace(_wander_creator=SimpleNamespace(_runtime_runner=SimpleNamespace(store=self.runtime_store)))
        with (
            patch("power_manager.guards.current_input_idle_seconds", return_value=600.0),
            patch("shared_state.get_pending_tasks", return_value=terminal_tasks),
            patch("shared_state.get_last_private_chat_time", return_value=None),
            patch("shared_state.get_wander_manager", return_value=fake_wm),
        ):
            self.assertTrue(check_sleep_safety(policy).allowed)

        kw_store = WanderRuntimeStore(Path(self.tmp.name) / "runtime_kw.db")
        kw_store.initialize()
        kw_controller = WanderRuntimeController(kw_store, clock=lambda: self.now, max_open_nodes=2)
        kw_run = WanderRun(session_id="main")
        kw_controller.apply_plan(
            kw_run,
            PlanDecision((ActivitySpec(EventType.KEYWORD_EXPANSION, GoalMode.OPEN_ENDED, None),), 15, {}, "estimate"),
        )
        fake_wm_kw = SimpleNamespace(_wander_creator=SimpleNamespace(_runtime_runner=SimpleNamespace(store=kw_store)))
        with (
            patch("power_manager.guards.current_input_idle_seconds", return_value=600.0),
            patch("shared_state.get_pending_tasks", return_value=terminal_tasks),
            patch("shared_state.get_last_private_chat_time", return_value=None),
            patch("shared_state.get_wander_manager", return_value=fake_wm_kw),
        ):
            res_wander = check_sleep_safety(policy)
            self.assertFalse(res_wander.allowed)
            self.assertIn(f"active_wander_run:{kw_run.run_id}", res_wander.reason)

    def test_unattended_wake_marks_raw_input_resume_while_manual_wake_does_not(self):
        import ctypes
        from power_manager.sentinel_integration import dispatch_wake_to_sentinel
        from silicon_perception.collection.raw_input_origin import InputOrigin, RawInputOriginTracker, _RAWMOUSE
        from silicon_perception.sentinel import SiliconSentinel

        self.assertEqual(ctypes.sizeof(_RAWMOUSE), 24)
        tracker = RawInputOriginTracker()
        self.assertTrue(tracker.record_origin(InputOrigin.PHYSICAL, when=100.0, is_keyboard=True))
        self.assertTrue(tracker.record_origin(InputOrigin.PHYSICAL, when=10000.0, mouse_motion=2))
        tracker.mark_unattended_power_resume(suppress_seconds=30.0, rollback_seconds=35.0, now=10004.0)
        snap = tracker.snapshot(now=10005.0)
        self.assertEqual(snap.physical_input_idle, 9905.0)
        self.assertTrue(snap.resume_suppressed)
        self.assertFalse(tracker.record_origin(InputOrigin.PHYSICAL, when=10010.0, mouse_motion=3))
        self.assertFalse(tracker.record_origin(InputOrigin.PHYSICAL, when=10013.0, mouse_motion=10))
        self.assertFalse(tracker.record_origin(InputOrigin.PHYSICAL, when=10013.1, mouse_motion=10))
        self.assertTrue(tracker.record_origin(InputOrigin.PHYSICAL, when=10013.2, mouse_motion=10))
        self.assertFalse(tracker.snapshot(now=10014.2).resume_suppressed)

        sentinel = SiliconSentinel.__new__(SiliconSentinel)
        sentinel._deferred_push = {}
        sentinel._current_pc_exe = None
        sentinel._pc_session_start = None
        sentinel._trigger_detector = None
        sentinel._store = None
        with (
            patch("silicon_perception.collection.raw_input_origin.get_input_origin_tracker") as get_tracker,
            patch.object(sentinel, "enqueue_power_wake", new=AsyncMock(return_value=None)),
        ):
            sched_event = WakeEvent(
                session=SleepSessionRecord(
                    session_id="s_sched",
                    plan_id="p_sched",
                    window_key="2026-12-18T00:30",
                    sleep_mode="sleep",
                    slept_at="2026-12-18T00:35:05",
                    requested_wake_at="2026-12-18T07:30:00",
                    effective_wake_at="2026-12-18T07:30:00",
                    actual_woke_at="2026-12-18T07:29:34",
                    wake_reason=WakeReason.SCHEDULED.value,
                ),
                plan=None,
                wake_reason=WakeReason.SCHEDULED.value,
                in_managed_window=True,
                next_window_end="2026-12-18T07:30:00",
                upcoming_alarms=[],
            )
            asyncio.run(dispatch_wake_to_sentinel(sched_event, sentinel=sentinel))
            get_tracker.return_value.mark_unattended_power_resume.assert_called_once()

            get_tracker.reset_mock()
            manual_event = WakeEvent(
                session=SleepSessionRecord(
                    session_id="s_man",
                    plan_id="p_man",
                    window_key="2026-12-18T00:30",
                    sleep_mode="sleep",
                    slept_at="2026-12-18T00:35:05",
                    requested_wake_at="2026-12-18T07:30:00",
                    effective_wake_at="2026-12-18T07:30:00",
                    actual_woke_at="2026-12-18T05:00:00",
                    wake_reason=WakeReason.MANUAL_EARLY_WAKE.value,
                ),
                plan=None,
                wake_reason=WakeReason.MANUAL_EARLY_WAKE.value,
                in_managed_window=True,
                next_window_end="2026-12-18T07:30:00",
                upcoming_alarms=[],
            )
            asyncio.run(dispatch_wake_to_sentinel(manual_event, sentinel=sentinel))
            get_tracker.return_value.mark_unattended_power_resume.assert_not_called()


if __name__ == "__main__":
    unittest.main()
