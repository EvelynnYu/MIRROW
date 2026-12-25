"""Sentinel wake integration: 4 wake triggers, memory query, and optional in-window reschedule."""

from __future__ import annotations

import logging
from typing import Any, Optional

from windows_power_mcp.models import WakeEvent, WakeReason

from .alarms import format_upcoming_alarms_fact

logger = logging.getLogger(__name__)

TRIGGER_MAP = {
    WakeReason.SCHEDULED.value: "pc_power_woke_scheduled",
    WakeReason.ALARM_EARLY_WAKE.value: "pc_power_woke_alarm",
    WakeReason.MANUAL_EARLY_WAKE.value: "pc_power_woke_early",
    WakeReason.MANUAL_NO_WAKE_TIME.value: "pc_power_woke_manual",
    WakeReason.SPURIOUS_HARDWARE_WAKE.value: "pc_power_woke_spurious",
    WakeReason.OVERDUE_IDLE_REBOOT.value: "pc_power_overdue_reboot",
    WakeReason.UNEXPECTED_RESUME.value: "pc_power_woke_manual",
}


def trigger_id_for_wake(wake_reason: str) -> str:
    return TRIGGER_MAP.get(str(wake_reason or ""), "pc_power_woke_manual")


def build_power_wake_context(event: WakeEvent) -> tuple[str, str, str]:
    """Return ``(trigger_id, objective_wake_context, memory_query)`` for a WakeEvent."""
    trigger_id = trigger_id_for_wake(event.wake_reason)
    s = event.session
    reason_lines = {
        "pc_power_woke_scheduled": "电脑已按你之前设定的起床时间自动唤醒。",
        "pc_power_woke_alarm": (
            f"因为已登记的闹钟/定时任务《{s.alarm_title or '定时提醒'}》（触发时间 {s.alarm_at or '即将到来'}），"
            "系统按规则提前叫醒了电脑。"
        ),
        "pc_power_woke_early": (
            f"你原定起床时间是 {s.effective_wake_at or s.requested_wake_at}，"
            f"人类伙伴在 {s.actual_woke_at} 提前开机/唤醒了电脑。"
        ),
        "pc_power_woke_manual": (
            f"你睡下时未设置自动起床时间，人类伙伴于 {s.actual_woke_at} 手动开机/唤醒了电脑。"
        ),
        "pc_power_woke_spurious": (
            f"你原定起床时间是 {s.effective_wake_at or s.requested_wake_at}，"
            f"电脑在 {s.actual_woke_at} 提前苏醒。Windows 系统日志显示本次唤醒源为 Unknown"
            "（非定时唤醒，也非键盘鼠标 InputHid 触发），属于 USB/外设硬件杂波误唤醒，并非人类伙伴主动开机。"
        ),
    }

    lines = [
        "[电脑电源苏醒事实]",
        reason_lines.get(trigger_id, "电脑刚刚从休眠/睡眠中醒来。"),
        f"睡下时间：{s.slept_at}；休眠方式：{'S3 睡眠' if s.sleep_mode == 'sleep' else 'S4 休眠'}；"
        f"原定起床：{s.requested_wake_at or '未设置'}；系统唤醒时间：{s.effective_wake_at or '未设置'}；"
        f"实际醒来：{s.actual_woke_at}。",
    ]
    if s.reboot_triggered:
        lines.append("本次苏醒后已顺带完成一次定期系统真重启以清理内核状态。")

    lines.append(format_upcoming_alarms_fact(event.upcoming_alarms))

    if event.in_managed_window:
        lines.append(
            f"当前时间仍在电源托管时段内（窗口将持续至 {event.next_window_end}）。"
            "如果需要在本次判断同时重新安排或婉拒后续睡眠，可在 JSON 中附带可选字段 "
            '"power_schedule_action":{"action":"schedule|decline|keep","sleep_at":"HH:MM或ISO","wake_at":"HH:MM或null","reason":"..."}；'
            "注意：若是因即将触发的闹钟提前醒来，重新设定的 sleep_at 不能早于该闹钟触发完成。"
        )
    else:
        lines.append("当前时间已超出今日电源托管时段。")

    lines.append("你可以自主决定这次醒来要不要向人类伙伴发消息（should_push=true 或 false 均可）。")

    memory_parts = ["电脑唤醒 起床 睡眠 作息"]
    if s.alarm_title:
        memory_parts.append(s.alarm_title)
    if trigger_id == "pc_power_woke_early":
        memory_parts.append("提前开机 早醒")
    elif trigger_id == "pc_power_woke_alarm":
        memory_parts.append("闹钟 提前醒来")
    elif trigger_id == "pc_power_woke_manual":
        memory_parts.append("手动开机 醒来")
    elif trigger_id == "pc_power_woke_spurious":
        memory_parts.append("硬件误唤醒 电源睡眠")

    return trigger_id, "\n".join(lines), " ".join(memory_parts)


async def apply_sentinel_schedule_action(
    action_payload: Optional[dict[str, Any]],
    *,
    service=None,
) -> Optional[dict[str, Any]]:
    """Apply AI's optional in-window reschedule/decline action emitted by Sentinel first layer."""
    if not isinstance(action_payload, dict):
        return None
    action = str(action_payload.get("action") or "").strip().lower()
    if not action or action == "keep":
        return None

    from .bridge import get_power_manager

    mgr = service or get_power_manager()
    if mgr is None:
        return {"ok": False, "error": "power_manager_unavailable"}

    status = await mgr.get_status()
    if not status.get("in_managed_window"):
        return {"ok": False, "error": "outside_managed_window"}

    reason = str(action_payload.get("reason") or "").strip()[:300]
    if action == "decline":
        return await mgr.decline_current_window(reason=reason or "sentinel_declined")
    if action == "cancel":
        return await mgr.cancel_schedule(reason=reason or "sentinel_cancelled")
    if action == "schedule":
        sleep_at = str(action_payload.get("sleep_at") or "").strip()
        raw_wake = action_payload.get("wake_at")
        wake_at = None if raw_wake in (None, "", "null", "None") else str(raw_wake).strip()
        return await mgr.set_schedule(sleep_at, wake_at, note=reason, source="sentinel")
    return None


async def dispatch_wake_to_sentinel(event: WakeEvent, *, sentinel=None) -> bool:
    """Record sleep gap and enqueue an immediate sentinel wake evaluation."""
    if sentinel is None:
        try:
            from silicon_perception import get_sentinel

            sentinel = get_sentinel()
        except Exception:
            sentinel = None

    if sentinel is None:
        logger.warning("Sentinel unavailable; cannot deliver power wake notification")
        return False

    trigger_id, wake_context, memory_query = build_power_wake_context(event)
    try:
        if hasattr(sentinel, "record_power_sleep_gap"):
            try:
                sentinel.record_power_sleep_gap(
                    slept_at=event.session.slept_at,
                    woke_at=event.session.actual_woke_at,
                    wake_reason=event.wake_reason,
                )
            except TypeError:
                sentinel.record_power_sleep_gap(
                    slept_at=event.session.slept_at,
                    woke_at=event.session.actual_woke_at,
                )
    except Exception:
        logger.debug("record_power_sleep_gap failed", exc_info=True)

    payload = {
        "trigger_id": trigger_id,
        "power_wake_context": wake_context,
        "power_wake_memory_query": memory_query,
        "wake_event": event.to_dict(),
    }
    if hasattr(sentinel, "enqueue_power_wake"):
        await sentinel.enqueue_power_wake(payload)
        return True
    return False
