"""经期区段是日历中连续的有效标记日，不另存一份周期表。"""
from datetime import date, datetime, timedelta
from uuid import uuid4

from . import database as db


def get_period_summary() -> dict:
    today = db._today_iso()
    with db._get_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT date_string FROM calendar_events "
            "WHERE event_type='period' AND is_active=1 ORDER BY date_string"
        ).fetchall()

    periods = []
    previous = None
    for (value,) in rows:
        try:
            day = date.fromisoformat(value)
        except (TypeError, ValueError):
            continue  # 旧事件接口允许自由文本日期。
        if day.isoformat() != value:
            continue
        if previous is not None and (day - previous).days == 1:
            periods[-1]["end"] = value
            periods[-1]["days"] += 1
        else:
            periods.append({"start": value, "end": value, "days": 1})
        previous = day

    periods.reverse()
    for period in periods:
        period["ongoing"] = period["start"] <= today <= period["end"]
    durations = [p["days"] for p in periods if p["end"] < today]
    count = len(durations)
    return {
        "today": today, "periods": periods, "sample_count": count,
        "single_days": durations[0] if count == 1 else None,
        "average_days": round(sum(durations) / count, 1) if count >= 2 else None,
    }


def change_period_range(start: date, end: date, *, remove: bool):
    """Apply the inclusive range atomically, including overlapping or retried edits."""
    span = (end - start).days + 1
    if span <= 0:
        raise ValueError("结束日期应在开始日期当天或之后")
    with db._get_conn() as conn:
        if remove:
            conn.execute("DELETE FROM calendar_events WHERE event_type='period' "
                         "AND is_active=1 AND date_string BETWEEN ? AND ?",
                         (start.isoformat(), end.isoformat()))
            return
        if span > 366:
            raise ValueError("一次最多可标记一年的日期")
        now = datetime.now().isoformat()
        conn.execute("BEGIN IMMEDIATE")
        for offset in range(span):
            value = (start + timedelta(days=offset)).isoformat()
            conn.execute(
                "INSERT INTO calendar_events (id, title, event_type, date_string, creator, created_at, updated_at) "
                "SELECT ?, '生理期', 'period', ?, '人类伙伴', ?, ? WHERE NOT EXISTS "
                "(SELECT 1 FROM calendar_events WHERE event_type='period' AND date_string=? AND is_active=1)",
                (str(uuid4()), value, now, now, value),
            )
