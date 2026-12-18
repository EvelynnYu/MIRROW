"""Small, factual display fields for reminder decisions; no model policy."""

import json
from datetime import datetime, timedelta, timezone

LOCAL_TIMEZONE = timezone(timedelta(hours=8))


def local_datetime(value):
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        return parsed.astimezone(LOCAL_TIMEZONE) if parsed.tzinfo else parsed
    except (ValueError, TypeError):
        return None


def natural_time(value) -> str:
    parsed = local_datetime(value)
    return f"{parsed.month}/{parsed.day} {parsed:%H:%M}" if parsed else "未记录"


def natural_date(value) -> str:
    parsed = local_datetime(value)
    return f"{parsed.year}.{parsed.month}.{parsed.day}" if parsed else "未记录"


def schedule_snapshot(task) -> str:
    return json.dumps({"trigger_type": task.trigger_type, "trigger_config": task.trigger_config,
                       "alarm_enabled": task.alarm_enabled}, ensure_ascii=False)


def schedule_receipt(task, action: str) -> dict:
    """Actual task fields frozen with its receipt, without another store."""
    return {'schedule_receipt': {
        'action': action, 'title': task.title,
        'trigger_type': getattr(task, 'trigger_type', ''),
        'trigger_config': getattr(task, 'trigger_config', {}),
        'created_at': getattr(task, 'created_at', ''),
        'alarm_enabled': getattr(task, 'alarm_enabled', False),
    }}


def read_schedule(record: dict) -> dict:
    try:
        value = json.loads(record.get("task_schedule_json") or "{}")
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


def schedule_label(snapshot: dict) -> str:
    config = snapshot.get("trigger_config") or {}
    if not isinstance(config, dict):
        return ""
    if snapshot.get("trigger_type") == "datetime":
        return f"一次，{natural_time(config.get('datetime'))}"
    if snapshot.get("trigger_type") != "cron":
        return ""
    cron = str(config.get("cron") or "").strip()
    parts = cron.split()
    if len(parts) != 5:
        return f"自定义日程：{cron}" if cron else ""
    minute, hour, day, month, weekday = parts
    if minute.isdigit() and hour.isdigit() and int(minute) < 60 and int(hour) < 24:
        clock = f"{int(hour):02}:{int(minute):02}"
        if day == month == "*":
            if weekday == "*":
                return f"每天{clock}"
            if weekday == "1-5":
                return f"工作日{clock}"
            if weekday in {"0,6", "6,0"}:
                return f"周末{clock}"
            # Same Sunday=0 convention as database._match_cron.
            if weekday in "0123456" and len(weekday) == 1:
                return f"每周{'日一二三四五六'[int(weekday)]}{clock}"
    return f"自定义日程：{cron}"


def reminder_number(stage) -> int:
    try:
        return max(0, int(stage or 0)) + 1
    except (ValueError, TypeError):
        return 1


def ordinal(number: int) -> str:
    return "第" + ("一二三四五六七八九十"[number - 1] if 1 <= number <= 10 else str(number)) + "次"
