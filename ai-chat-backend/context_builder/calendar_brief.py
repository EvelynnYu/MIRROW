"""私聊按需日历事实注入（ZONE_CONTEXT），覆盖纪念日、节日与重要节气。"""
import logging
import re
import sqlite3
from datetime import date, datetime, timedelta
from typing import Iterable, List, Optional

from calendar_manager import database as db

_TOPIC = re.compile(
    r"纪念日|周年|生日|节日|节气|过节|农历|法定节假日|调休|放假|日历|"
    r"元旦|情人节|520|劳动节|儿童节|国庆|平安夜|圣诞|跨年|"
    r"春节|过年|元宵|清明|端午|七夕|中秋|重阳|腊八|小年|除夕|"
    r"立春|惊蛰|春分|立夏|夏至|立秋|秋分|立冬|大雪|冬至"
)

_FOLLOW_UP = re.compile(
    r"(?:还有哪些|都有哪些|都是哪天|分别是哪天|还有几天|几月几号|几号|什么时候|哪天来着|"
    r"纪念日都有啥|都设了什么|算了什么|还差几天)"
    r"(?:呀|啊|呢|嘛|吗|来着|了)?[？?。！!]*"
)


def _last_turn_mentions_calendar(history: Iterable) -> bool:
    for message in reversed(list(history or ())):
        meta = message if isinstance(message, dict) else message.metadata
        if meta.get("role") not in ("assistant", "user") or any(
            meta.get(key)
            for key in (
                "is_reminder",
                "is_sentinel",
                "is_wander",
                "event_type",
                "provider_internal",
                "notification_projection",
            )
        ):
            continue
        content = message.get("content") if isinstance(message, dict) else message.content
        if isinstance(content, str) and _TOPIC.search(content):
            return True
        if meta["role"] == "user":
            break
    return False


def _next_memorial_date(mm_dd: str, today_date: date) -> Optional[date]:
    try:
        month, day = int(mm_dd[:2]), int(mm_dd[3:5])
    except (ValueError, IndexError):
        return None
    for y_offset in range(0, 9):
        year = today_date.year + y_offset
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if candidate >= today_date:
            return candidate
    return None


def _countdown_label(days_away: int) -> str:
    if days_away == 0:
        return "就是今天"
    if days_away == 1:
        return "明天"
    if days_away == 2:
        return "后天"
    return f"还有{days_away}天"


def _title_keywords(title: str) -> List[str]:
    keys = [title]
    if title.endswith("节") and len(title) >= 3:
        keys.append(title[:-1])
    if title == "跨年夜":
        keys.append("跨年")
    return keys


def calendar_chat_brief(
    text: str,
    history: Iterable = (),
    *,
    today: Optional[datetime] = None,
) -> str:
    """当私聊涉及纪念日、生日、节日或节气时，返回当前生效日历客观事实。"""
    text = (text or "").strip()
    if not _TOPIC.search(text) and not (
        _FOLLOW_UP.fullmatch(text) and _last_turn_mentions_calendar(history)
    ):
        return ""

    now_dt = today or datetime.now()
    today_date = now_dt.date()
    today_iso = today_date.isoformat()
    horizon_iso = (today_date + timedelta(days=45)).isoformat()

    try:
        with db._get_conn() as conn:
            mem_rows = conn.execute(
                """SELECT * FROM calendar_events
                   WHERE event_type='memorial' AND is_active=1
                   ORDER BY date_string ASC, created_at ASC"""
            ).fetchall()
            sys_rows = conn.execute(
                """SELECT * FROM calendar_events
                   WHERE event_type IN ('festival', 'solar_term') AND is_active=1
                     AND date_string >= ?
                   ORDER BY date_string ASC, title ASC""",
                (today_iso,),
            ).fetchall()
    except sqlite3.Error:
        logging.getLogger(__name__).warning("日历纪念日记录暂不可读", exc_info=True)
        return "日历纪念日与节日记录本轮未能读取。"

    lines: List[str] = ["日历纪念日与节日事实（只读）："]

    if mem_rows:
        lines.append("当前生效纪念日（按每年 MM-DD 循环）：")
        for row in mem_rows:
            ev = db._row_to_event(row)
            mm_dd = ev.date_string[5:] if len(ev.date_string) >= 10 else ev.date_string
            next_dt = _next_memorial_date(mm_dd, today_date)
            if next_dt is not None:
                days_away = (next_dt - today_date).days
                next_info = _countdown_label(days_away)
            else:
                next_info = "待定"
            origin_y = ""
            if ev.created_at and len(ev.created_at) >= 4 and ev.created_at[:4].isdigit():
                origin_y = f"·记于{ev.created_at[:4]}年"
            desc = (ev.description or "").strip()
            if len(desc) > 50:
                desc = desc[:47] + "..."
            em = f"（{ev.emotion}）" if ev.emotion else ""
            detail = f"：{desc}" if desc else ""
            lines.append(
                f"  - {mm_dd} 《{ev.title}》[{ev.creator}创建{origin_y}，{next_info}]{em}{detail}"
            )
    else:
        lines.append("当前生效纪念日：暂无。")

    # 近期节日/节气（45天内最多6项）+ 本轮点名查询到的远期节日/节气
    upcoming_items = []
    seen_ids = set()
    type_tag = {"festival": "节日", "solar_term": "节气"}

    for row in sys_rows:
        ev = db._row_to_event(row)
        is_near = ev.date_string <= horizon_iso and len(upcoming_items) < 6
        is_named = any(k in text for k in _title_keywords(ev.title))
        if (is_near or is_named) and ev.id not in seen_ids:
            # 点名查的远期节日同一名称只取最近的一次
            if not is_near and any(item[1] == ev.title for item in upcoming_items):
                continue
            seen_ids.add(ev.id)
            ev_date = date.fromisoformat(ev.date_string)
            days_away = (ev_date - today_date).days
            upcoming_items.append((
                ev.date_string,
                ev.title,
                type_tag.get(ev.event_type, ev.event_type),
                _countdown_label(days_away),
            ))

    if upcoming_items:
        lines.append("近期及提及节日/节气：")
        for d_str, title, tag, away_label in upcoming_items:
            lines.append(f"  - {d_str} 《{title}》[{tag}，{away_label}]")

    return "\n".join(lines)
