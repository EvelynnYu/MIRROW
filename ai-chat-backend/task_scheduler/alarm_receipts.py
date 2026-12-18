"""Native device acknowledgements projected as quiet, factual history cards."""


async def publish_dismissed(manager, record: dict) -> bool:
    from .reminder_presentation import natural_time
    title = record.get("task_title") or "闹钟"
    text = (f"⏰ 人类伙伴按掉了手机闹钟「{title}」\n"
            f"按掉时间：{natural_time(record.get('alarm_dismissed_at'))}\n"
            f"回复预留至：{natural_time(record.get('grace_due_at'))}（5 分钟）。")
    result = await manager._checkup_notifier(
        record.get("session_id") or manager._current_session_id or "",
        f"{record['id']}:dismissed", event_type="reminder_alarm", content=text,
        metadata={"items": [{"tool": "mobile_alarm", "status": "success",
                              "description": "手机闹钟按掉回执", "result": text}]})
    return isinstance(result, dict) and bool(result.get("mutated") or result.get("reason") == "already_persisted")
