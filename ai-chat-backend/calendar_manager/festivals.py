"""
日历节假日、农历传统节日与二十四节气（重要节气）双轨离线同步模块

- 公历轨道（按公历年 solar_synced_{year} 标记）:
  - 9 个固定公历节日（元旦、情人节、劳动节、520、儿童节、国庆节、平安夜、圣诞节、跨年夜）
  - 法定休息日与周末（委托 database.sync_rest_days_for_year，2027+ 无官宣表时自动回退周末）
- 农历轨道（按农历年 lunar_synced_{lunar_year} 标记）:
  - 10 个传统节日（春节、元宵节、清明节、端午节、七夕节、中秋节、重阳节、腊八节、小年、除夕）
  - 10 个重要节气（立春、惊蛰、春分、立夏、夏至、立秋、秋分、立冬、大雪、冬至；清明已并入清明节不重复）

所有写入按确定性 ID 幂等 upsert，creator='system'，is_active=1，保留既有 last_scanned_at。
"""
import hashlib
import logging
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from . import database as db

logger = logging.getLogger(__name__)

SYNC_VERSION = "v1"

# 公历固定节日: (MM-DD, title, description)
SOLAR_FESTIVALS: Tuple[Tuple[str, str, str], ...] = (
    ("01-01", "元旦", "公历新年伊始"),
    ("02-14", "情人节", "公历情人节"),
    ("05-01", "劳动节", "国际劳动节"),
    ("05-20", "520", "网络情人节"),
    ("06-01", "儿童节", "国际儿童节"),
    ("10-01", "国庆节", "国庆节"),
    ("12-24", "平安夜", "平安夜"),
    ("12-25", "圣诞节", "圣诞节"),
    ("12-31", "跨年夜", "公历年末跨年夜"),
)

# 农历传统节日（正月初一至腊月廿三，另加清明节与除夕）: (month, day, title, description)
LUNAR_FESTIVALS: Tuple[Tuple[int, int, str, str], ...] = (
    (1, 1, "春节", "农历正月初一，新春佳节"),
    (1, 15, "元宵节", "农历正月十五，上元元宵"),
    (5, 5, "端午节", "农历五月初五，端午安康"),
    (7, 7, "七夕节", "农历七月初七，乞巧七夕"),
    (8, 15, "中秋节", "农历八月十五，月圆中秋"),
    (9, 9, "重阳节", "农历九月初九，登高重阳"),
    (12, 8, "腊八节", "农历腊月初八，腊八节"),
    (12, 23, "小年", "农历腊月廿三，北方小年"),
)

# 精选 10 个重要节气（清明已按“清明节”计入传统节日，此处不重复）
IMPORTANT_SOLAR_TERMS: Dict[str, str] = {
    "立春": "二十四节气之首，万物生发",
    "惊蛰": "春雷惊蛰，气温回暖",
    "春分": "昼夜平分，仲春时节",
    "立夏": "孟夏伊始，绿意渐浓",
    "夏至": "白昼最长，盛夏将至",
    "立秋": "孟秋初至，暑热渐退",
    "秋分": "昼夜均分，秋意渐深",
    "立冬": "孟冬来临，宜添衣保暖",
    "大雪": "仲冬大雪，岁寒清冽",
    "冬至": "夜最长昼渐长，冬至安康",
}


def _system_event_id(event_type: str, date_string: str, title: str) -> str:
    digest = hashlib.sha1(
        f"{event_type}|{date_string}|{title}".encode("utf-8")
    ).hexdigest()[:16]
    return f"sys_{digest}"


def _upsert_system_events(rows: List[Tuple[str, str, str, str]]) -> int:
    """幂等写入系统节日/节气，返回新插入记录数；已有记录仅更新文案并保留 last_scanned_at。"""
    if not rows:
        return 0
    now_iso = datetime.now().isoformat()
    inserted = 0
    with db._get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            for event_type, date_string, title, description in rows:
                ev_id = _system_event_id(event_type, date_string, title)
                existing = conn.execute(
                    "SELECT id FROM calendar_events WHERE id=?",
                    (ev_id,),
                ).fetchone()
                if existing is None:
                    inserted += 1
                conn.execute(
                    """INSERT INTO calendar_events
                       (id, title, description, event_type, date_string, creator,
                        emotion, last_scanned_at, is_active, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, 'system', '', NULL, 1, ?, ?)
                       ON CONFLICT(id) DO UPDATE SET
                           title=excluded.title,
                           description=excluded.description,
                           creator='system',
                           is_active=1,
                           updated_at=excluded.updated_at""",
                    (ev_id, title, description, event_type, date_string, now_iso, now_iso),
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return inserted


def sync_solar_year(year: int) -> Dict[str, int]:
    """同步指定公历年的法定休息日/周末与 9 个公历固定节日。"""
    rest_days = db.sync_rest_days_for_year(year)
    rows: List[Tuple[str, str, str, str]] = [
        ("festival", f"{year}-{mm_dd}", title, desc)
        for mm_dd, title, desc in SOLAR_FESTIVALS
    ]
    inserted = _upsert_system_events(rows)
    db.set_system_state(f"solar_synced_{year}", SYNC_VERSION)
    db.set_system_state(f"rest_days_synced_{year}", "1")
    logger.info(
        f"日历公历同步完成: {year} 年（休息日新增 {rest_days}，公历节日 {len(rows)} 项，新写 {inserted}）"
    )
    return {
        "year": year,
        "rest_days": rest_days,
        "festivals": len(rows),
        "inserted": inserted,
    }


def sync_lunar_year(lunar_year: int) -> Dict[str, int]:
    """同步指定农历年的传统节日（含清明节、除夕）与 10 个重要节气。"""
    from lunar_python import Lunar

    start_solar = Lunar.fromYmd(lunar_year, 1, 1).getSolar()
    chuxi_solar = Lunar.fromYmd(lunar_year + 1, 1, 1).getSolar().next(-1)

    rows: List[Tuple[str, str, str, str]] = []
    fest_count = 0
    term_count = 0

    for month, day, title, desc in LUNAR_FESTIVALS:
        solar_ymd = Lunar.fromYmd(lunar_year, month, day).getSolar().toYmd()
        rows.append(("festival", solar_ymd, title, desc))
        fest_count += 1

    rows.append(("festival", chuxi_solar.toYmd(), "除夕", "农历岁末除夕，辞旧迎新"))
    fest_count += 1

    total_days = chuxi_solar.subtract(start_solar) + 1
    for offset in range(total_days):
        cur_solar = start_solar.next(offset)
        jieqi = cur_solar.getLunar().getJieQi()
        if not jieqi:
            continue
        ymd = cur_solar.toYmd()
        if jieqi == "清明":
            rows.append(("festival", ymd, "清明节", "二十四节气清明，慎终追远、踏青时节"))
            fest_count += 1
        elif jieqi in IMPORTANT_SOLAR_TERMS:
            rows.append(("solar_term", ymd, jieqi, IMPORTANT_SOLAR_TERMS[jieqi]))
            term_count += 1

    inserted = _upsert_system_events(rows)
    db.set_system_state(f"lunar_synced_{lunar_year}", SYNC_VERSION)
    logger.info(
        f"日历农历同步完成: 农历 {lunar_year} 年（节日 {fest_count}，重要节气 {term_count}，新写 {inserted}）"
    )
    return {
        "lunar_year": lunar_year,
        "festivals": fest_count,
        "solar_terms": term_count,
        "inserted": inserted,
    }


def current_lunar_year(now: Optional[datetime] = None) -> int:
    """获取当前日期对应的农历年份。"""
    from lunar_python import Solar

    dt = now or datetime.now()
    return Solar.fromYmd(dt.year, dt.month, dt.day).getLunar().getYear()


def ensure_synced(now: Optional[datetime] = None, force: bool = False) -> Dict[str, List[int]]:
    """
    双轨检查并按需同步当前与下一公历年、当前（含当年 1 月衔接）与下一农历年。

    - 每年 1 月 1 日后自动补齐下一公历年；
    - 每年农历正月初一后自动补齐下一农历年；
    - 仅同步缺失标记的年份，重复调用开销极低。
    """
    from lunar_python import Solar

    dt = now or datetime.now()
    solar_year = dt.year
    ly = current_lunar_year(dt)
    jan1_ly = Solar.fromYmd(solar_year, 1, 1).getLunar().getYear()

    solar_targets = [solar_year, solar_year + 1]
    lunar_targets: List[int] = []
    for candidate in (jan1_ly, ly, ly + 1):
        if candidate not in lunar_targets:
            lunar_targets.append(candidate)

    synced_solar: List[int] = []
    for y in solar_targets:
        if force or db.get_system_state(f"solar_synced_{y}") != SYNC_VERSION:
            sync_solar_year(y)
            synced_solar.append(y)

    synced_lunar: List[int] = []
    for target_ly in lunar_targets:
        if force or db.get_system_state(f"lunar_synced_{target_ly}") != SYNC_VERSION:
            sync_lunar_year(target_ly)
            synced_lunar.append(target_ly)

    return {"solar_years": synced_solar, "lunar_years": synced_lunar}
