"""
日历纪念日 → 事件纪 (Event Chronicle) 重要事件单向同步

纪念日在日历表中使用虚拟年份 `0000-MM-DD` 表达每年周年循环，
而事件纪 `important_events` 使用真实发生日期 `YYYY-MM-DD` 记录人生里程碑。
新建或激活纪念日时，自动将其建立年份写入 `important_events`，并按日期+标题去重。
"""
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from . import database as db
from .models import CalendarEvent

logger = logging.getLogger(__name__)


def extract_origin_year(
    raw_date: str,
    created_at: str = "",
    explicit_year: Optional[int] = None,
) -> int:
    """解析纪念日的建立年份（优先显式年份 → raw_date 年份 → created_at 年份 → 当前年）。"""
    if explicit_year is not None:
        try:
            y = int(explicit_year)
            if 1900 <= y <= 2100:
                return y
        except (TypeError, ValueError):
            pass

    if raw_date:
        head = raw_date.split("-")[0]
        if head.isdigit():
            y = int(head)
            if 1900 <= y <= 2100:
                return y

    if created_at and len(created_at) >= 4 and created_at[:4].isdigit():
        y = int(created_at[:4])
        if 1900 <= y <= 2100:
            return y

    return datetime.now().year


def _resolve_full_date(year: int, mm_dd: str) -> str:
    candidate = f"{year:04d}-{mm_dd}"
    try:
        datetime.strptime(candidate, "%Y-%m-%d")
        return candidate
    except ValueError:
        # 若为 02-29 且该建立年非闰年，退到 02-28 避免非法日期写入
        if mm_dd == "02-29":
            return f"{year:04d}-02-28"
        raise


def sync_memorial_to_chronicle(
    event: CalendarEvent,
    *,
    origin_year: Optional[int] = None,
    chronicle: Any = None,
) -> Optional[str]:
    """将生效的纪念日按建立年份同步至事件纪 important_events；已存在或非有效纪念日跳过。"""
    if not event or event.event_type != "memorial" or not event.is_active:
        return None

    parts = (event.date_string or "").split("-")
    if len(parts) != 3:
        return None
    mm_dd = f"{parts[1].zfill(2)}-{parts[2].zfill(2)}"

    try:
        if chronicle is None:
            from event_chronicle import get_global_chronicle

            chronicle = get_global_chronicle()
        if chronicle is None:
            return None

        from event_chronicle import DATE_PRECISION_FULL, ImportantEvent

        year = extract_origin_year(event.date_string, event.created_at or "", origin_year)
        full_date = _resolve_full_date(year, mm_dd)
        imp_id = f"cal_mem_{event.id[:12]}"

        if chronicle.get_important_event(imp_id) is not None:
            return None

        norm_title = (event.title or "").strip()
        for existing in chronicle.list_important_events_all():
            if existing.date_string == full_date and norm_title and norm_title in existing.event_text:
                return None

        desc = (event.description or "").strip()
        event_text = f"{norm_title}：{desc}" if desc else norm_title
        now_iso = datetime.now().isoformat()
        created_at = event.created_at or now_iso

        imp = ImportantEvent(
            id=imp_id,
            date_string=full_date,
            date_precision=DATE_PRECISION_FULL,
            event_text=event_text,
            emotion=event.emotion or "",
            created_at=created_at,
            updated_at=now_iso,
        )
        return chronicle.add_important_event(imp)
    except Exception as exc:
        logger.warning(f"同步纪念日至事件纪失败 ({getattr(event, 'id', '')}): {exc}")
        return None


def backfill_active_memorials_to_chronicle(*, chronicle: Any = None) -> List[Dict[str, str]]:
    """一次性回填所有当前生效纪念日的建立年份至事件纪 important_events（幂等去重）。"""
    events = [ev for ev in db.list_events() if ev.event_type == "memorial" and ev.is_active]
    # 同日期同标题优先保留 AI 创建 / 描述更完整条目，避免同一年重复录入
    events.sort(
        key=lambda ev: (
            ev.date_string,
            0 if ev.creator in ("K", "AI") else 1,
            -len(ev.description or ""),
            ev.created_at or "",
        )
    )
    inserted: List[Dict[str, str]] = []
    for ev in events:
        imp_id = sync_memorial_to_chronicle(ev, chronicle=chronicle)
        if imp_id:
            year = extract_origin_year(ev.date_string, ev.created_at or "")
            inserted.append({
                "id": imp_id,
                "date_string": _resolve_full_date(year, ev.date_string[5:]),
                "title": ev.title,
            })
    return inserted
