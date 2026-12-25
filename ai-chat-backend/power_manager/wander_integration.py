"""Wander integration for EventType.POWER_SCHEDULE (电源托管计划)."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Awaitable, Callable, Optional

from wander_manager.event_types import EventType
from wander_manager.flash_structured import FlashJsonResult, call_flash_json_detailed
from wander_manager.node_execution_adapter import NodeExecutionResult, NodeExecutionStatus
from windows_power_mcp.models import WakeReason

from .alarms import collect_upcoming_alarms, format_upcoming_alarms_fact

logger = logging.getLogger(__name__)

_POWER_PLAN_INSTRUCTION = """这是当前托管窗口内的电脑电源托管规划。你可以决定今晚让电脑何时进入休息（睡眠/休眠）、何时自动唤醒，也可以选择不设自动起床时间（留空/null 表示由人类伙伴手动开机），或取消/暂时不睡。
请只输出一个 JSON 对象：
{
  "action": "schedule|cancel|decline|keep",
  "sleep_at": "HH:MM 或 YYYY-MM-DDTHH:MM:SS（action=schedule 时必填）",
  "wake_at": "HH:MM 或 YYYY-MM-DDTHH:MM:SS 或 null（允许不设起床时间）",
  "reason": "简短说明你的想法与安排"
}
注意：sleep_at 需落在当前托管时间段内；wake_at 可以超出托管时段结束时间，也可以填 null（由人类伙伴手动开机）。如果未来排期里有闹钟或定时任务，系统会自动提前醒来保证它准时触发；若已有明确安排且无需改动可填 keep，若今晚不打算自动睡眠可填 decline。"""


def _build_power_plan_instruction(status: dict[str, Any]) -> str:
    policy = status.get("policy") or {}
    active_plan = status.get("active_plan")
    if (
        isinstance(active_plan, dict)
        and active_plan.get("source") == "default_schedule"
        and policy.get("default_sleep_time")
    ):
        sleep_hhmm = str(active_plan.get("sleep_at") or "")[11:16] or str(active_plan.get("sleep_at") or "")
        eff_wake = active_plan.get("effective_wake_at")
        if eff_wake:
            wake_hhmm = str(eff_wake)[11:16] or str(eff_wake)
            plan_desc = f"{sleep_hhmm} 入睡、{wake_hhmm} 唤醒"
            if (
                active_plan.get("wake_override_reason") == WakeReason.ALARM_EARLY_WAKE.value
                and active_plan.get("wake_override_alarm_title")
            ):
                plan_desc += f"（因闹钟《{active_plan.get('wake_override_alarm_title')}》已提前）"
        else:
            plan_desc = f"{sleep_hhmm} 入睡（未设自动起床时间，由人类伙伴手动开机）"
        return (
            f"今晚的休眠计划是{plan_desc}（每日默认休息计划），确认是否需要更新？\n"
            "请只输出一个 JSON 对象：\n"
            "{\n"
            '  "action": "keep|schedule|cancel|decline",\n'
            '  "sleep_at": "HH:MM 或 YYYY-MM-DDTHH:MM:SS（action=schedule 时必填）",\n'
            '  "wake_at": "HH:MM 或 YYYY-MM-DDTHH:MM:SS 或 null（允许不设起床时间）",\n'
            '  "reason": "简短说明你的想法与安排"\n'
            "}\n"
            "注意：保持默认计划不变请填 keep；需要修改时间请填 schedule（sleep_at 需落在当前托管时间段内，wake_at 可超出托管时段结束时间或填 null）；今晚取消默认休眠请填 cancel 或 decline。如果未来排期里有闹钟或定时任务，系统会自动提前醒来保证它准时触发。"
        )
    return _POWER_PLAN_INSTRUCTION


def _format_recent_history(history: list[dict[str, Any]]) -> str:
    if not history:
        return "暂无历史睡眠/唤醒记录。"
    reason_labels = {
        WakeReason.SCHEDULED.value: "按设定起床时间自动唤醒",
        WakeReason.ALARM_EARLY_WAKE.value: "因闹钟/定时任务提前叫醒",
        WakeReason.MANUAL_EARLY_WAKE.value: "人类伙伴提前开机/唤醒",
        WakeReason.MANUAL_NO_WAKE_TIME.value: "未设起床时间，由人类伙伴手动开机",
        WakeReason.UNEXPECTED_RESUME.value: "意外中断/恢复",
    }
    lines = ["近期电脑休息与唤醒记录："]
    for item in history[:4]:
        slept = item.get("slept_at") or "?"
        req_wake = item.get("requested_wake_at") or "未设置"
        actual = item.get("actual_woke_at") or "尚未醒来"
        reason = reason_labels.get(str(item.get("wake_reason") or ""), str(item.get("wake_reason") or "未知"))
        extra = f"（关联闹钟：{item.get('alarm_title')}）" if item.get("alarm_title") else ""
        lines.append(f"- 睡下 {slept}｜原定起床 {req_wake}｜实际醒来 {actual}｜{reason}{extra}")
    return "\n".join(lines)


def build_power_planning_facts(
    status: dict[str, Any],
    history: list[dict[str, Any]],
    *,
    schedule_text: str = "",
    day_end_text: str = "",
) -> str:
    policy = status.get("policy") or {}
    active_plan = status.get("active_plan")
    alarms_raw = status.get("upcoming_alarms") or []
    parts = [
        f"[当前时间]\n{status.get('now') or datetime.now().isoformat(timespec='seconds')}",
        (
            "[电源托管配置]\n"
            f"状态：{'已开启' if policy.get('enabled') else '已关闭'}；"
            f"托管时间段：{policy.get('window_start')} ~ {policy.get('window_end')}"
            f"（{'当前在托管时段内' if status.get('in_managed_window') else '当前不在托管时段内'}）；"
            f"休眠方式：{'S3 睡眠' if policy.get('sleep_mode') == 'sleep' else 'S4 休眠'}；"
            f"闹钟提前唤醒：{policy.get('alarm_lead_minutes', 5)} 分钟；"
            f"定期自动重启：{'每 ' + str(policy.get('periodic_reboot_days', 5)) + ' 天' if policy.get('periodic_reboot_enabled') else '关闭'}"
            + (f"（上次真重启：{policy.get('last_real_reboot_at')}）" if policy.get("last_real_reboot_at") else "")
            + (
                f"；每日默认休息：{policy.get('default_sleep_time')} ~ "
                f"{policy.get('default_wake_time') or '未设起床（手动开机）'}"
                if policy.get("default_sleep_time")
                else ""
            )
        ),
    ]
    if active_plan:
        parts.append(
            "[当前生效的电源计划]\n"
            f"状态：{active_plan.get('status')}"
            + ("（每日默认休息计划）" if active_plan.get("source") == "default_schedule" else "")
            + f"；计划睡眠：{active_plan.get('sleep_at')}；"
            f"AI 设定起床：{active_plan.get('requested_wake_at') or '未设置（手动开机）'}；"
            f"实际系统唤醒：{active_plan.get('effective_wake_at') or '未设置'}"
            + (f"（因 {active_plan.get('wake_override_alarm_title')} 提前）" if active_plan.get("wake_override_reason") == WakeReason.ALARM_EARLY_WAKE.value else "")
            + (f"；备注：{active_plan.get('note')}" if active_plan.get("note") else "")
        )
    else:
        parts.append("[当前生效的电源计划]\n暂无。")

    if schedule_text:
        parts.append(f"[当前日程与提醒]\n{schedule_text}")
    else:
        from windows_power_mcp.models import ExternalAlarm
        alarms = [ExternalAlarm(**item) for item in alarms_raw] if alarms_raw else collect_upcoming_alarms()
        parts.append(f"[闹钟冲突检查]\n{format_upcoming_alarms_fact(alarms)}")

    if day_end_text:
        parts.append(f"[今日日结状态]\n{day_end_text}")

    parts.append(f"[历史记录]\n{_format_recent_history(history)}")
    return "\n\n".join(parts)


async def execute_power_schedule_node(
    activity: dict[str, Any],
    decision_context: Any,
    *,
    service=None,
    llm_caller: Callable[..., Awaitable[FlashJsonResult]] = call_flash_json_detailed,
    context_builder: Optional[Callable[..., Awaitable[Any]]] = None,
) -> NodeExecutionResult:
    """Execute one Wander POWER_SCHEDULE node and persist AI's decision."""
    from .bridge import get_power_manager

    mgr = service or get_power_manager()
    if mgr is None:
        return NodeExecutionResult(
            NodeExecutionStatus.SKIPPED,
            summary="自主电源托管服务尚未启动",
            error="power_manager_unavailable",
        )

    status = await mgr.get_status()
    if not (status.get("policy") or {}).get("enabled"):
        return NodeExecutionResult(
            NodeExecutionStatus.SKIPPED,
            summary="自主电源托管未开启",
            error="power_management_disabled",
        )

    history = mgr.get_history(limit=5)
    try:
        from task_scheduler.schedule_context import current_schedule_context
        schedule_text = current_schedule_context()
    except Exception:
        schedule_text = ""

    try:
        from auto_sleep_day_end import day_end_planning_fact
        day_end_text = day_end_planning_fact()
    except Exception:
        day_end_text = ""

    runtime_facts = build_power_planning_facts(
        status, history, schedule_text=schedule_text, day_end_text=day_end_text
    )
    persona = getattr(decision_context, "persona", "") if decision_context else ""
    session_id = getattr(decision_context, "session_id", "") if decision_context else ""

    if context_builder is not None:
        built = await context_builder(
            "WANDER_ACTIVITY",
            wander_runtime_text=runtime_facts,
            persona=persona,
            session_id=session_id,
            context_query="电脑睡眠 关机 起床 闹钟 电源托管",
        )
    else:
        from context_builder.builder import ContextBuilder

        built = await ContextBuilder.build(
            "WANDER_ACTIVITY",
            wander_runtime_text=runtime_facts,
            persona=persona,
            session_id=session_id,
            context_query="电脑睡眠 关机 起床 闹钟 电源托管",
        )

    from context_builder.assembly import assemble_context_result
    from context_builder.channel_projection import backend_turn

    messages = assemble_context_result(built) + [backend_turn(_build_power_plan_instruction(status))]
    detailed = await llm_caller(
        messages=messages,
        temperature=0.3,
        max_tokens=4096,
        route_label="wander_power_schedule",
    )
    if detailed.status != "ok" or not isinstance(detailed.parsed, dict):
        return NodeExecutionResult(
            NodeExecutionStatus.FAILED,
            summary="电源托管规划未能取得有效结构化回复",
            error=detailed.error or "invalid_power_plan_response",
            audit_model=detailed.model or "wander_power_schedule",
            audit_input={"runtime_facts": runtime_facts},
            audit_raw_output=detailed.raw_content,
            audit_reasoning=detailed.reasoning,
            audit_usage=dict(detailed.usage or {}),
        )

    parsed = detailed.parsed
    action = str(parsed.get("action") or "keep").strip().lower()
    reason = str(parsed.get("reason") or "").strip()[:300]

    if action == "schedule":
        sleep_at = str(parsed.get("sleep_at") or "").strip()
        raw_wake = parsed.get("wake_at")
        wake_at = None if raw_wake in (None, "", "null", "None") else str(raw_wake).strip()
        outcome = await mgr.set_schedule(sleep_at, wake_at, note=reason, source="wander")
        if not outcome.get("ok"):
            return NodeExecutionResult(
                NodeExecutionStatus.FAILED,
                summary=f"电源计划未能登记：{outcome.get('message') or outcome.get('error')}",
                payload={"decision": parsed, "outcome": outcome},
                error=str(outcome.get("error") or "schedule_rejected"),
                audit_model=detailed.model or "wander_power_schedule",
                audit_input={"runtime_facts": runtime_facts},
                audit_raw_output=detailed.raw_content,
                audit_reasoning=detailed.reasoning,
                audit_usage=dict(detailed.usage or {}),
            )
        plan = outcome["plan"]
        override = outcome.get("alarm_override") or {}
        wake_text = plan.get("effective_wake_at") or "未设置自动起床时间（由人类伙伴手动开机）"
        summary = f"已安排电脑于 {plan.get('sleep_at')} 进入休息，唤醒时间：{wake_text}。"
        if override.get("applied") and override.get("alarm"):
            summary += f"（因闹钟《{override['alarm'].get('title')}》已自动提前唤醒）"
        return NodeExecutionResult(
            NodeExecutionStatus.SUCCEEDED,
            completion_signal="power_schedule_set",
            summary=summary,
            payload={"decision": parsed, "plan": plan, "alarm_override": override},
            side_effect_refs={"power_plan_id": plan.get("plan_id")},
            audit_model=detailed.model or "wander_node_review",
            audit_input={"runtime_facts": runtime_facts},
            audit_raw_output=detailed.raw_content,
            audit_reasoning=detailed.reasoning,
            audit_usage=dict(detailed.usage or {}),
        )

    if action == "cancel":
        outcome = await mgr.cancel_schedule(reason=reason or "wander_cancelled")
        return NodeExecutionResult(
            NodeExecutionStatus.SUCCEEDED,
            completion_signal="power_schedule_cancelled",
            summary="已取消当前电脑睡眠/唤醒计划。" + (f"（{reason}）" if reason else ""),
            payload={"decision": parsed, "outcome": outcome},
            audit_model=detailed.model or "wander_node_review",
            audit_input={"runtime_facts": runtime_facts},
            audit_raw_output=detailed.raw_content,
            audit_reasoning=detailed.reasoning,
            audit_usage=dict(detailed.usage or {}),
        )

    if action == "decline":
        outcome = await mgr.decline_current_window(reason=reason or "wander_declined")
        return NodeExecutionResult(
            NodeExecutionStatus.SUCCEEDED,
            completion_signal="power_window_declined",
            summary="决定本次托管时段先不自动睡眠。" + (f"（{reason}）" if reason else ""),
            payload={"decision": parsed, "outcome": outcome},
            audit_model=detailed.model or "wander_node_review",
            audit_input={"runtime_facts": runtime_facts},
            audit_raw_output=detailed.raw_content,
            audit_reasoning=detailed.reasoning,
            audit_usage=dict(detailed.usage or {}),
        )

    return NodeExecutionResult(
        NodeExecutionStatus.SUCCEEDED,
        completion_signal="power_schedule_kept",
        summary="查看了电脑电源托管状态，维持当前安排不变。" + (f"（{reason}）" if reason else ""),
        payload={"decision": parsed},
        audit_model=detailed.model or "wander_node_review",
        audit_input={"runtime_facts": runtime_facts},
        audit_raw_output=detailed.raw_content,
        audit_reasoning=detailed.reasoning,
        audit_usage=dict(detailed.usage or {}),
    )
