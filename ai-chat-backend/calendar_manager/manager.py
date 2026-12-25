"""
日历管理器 - 核心逻辑

管理日历事件的 CRUD、每日扫描、年度归档和 WebSocket 推送。
与 TaskManager 独立运作，复用相同的单例/WebSocket 连接池模式。

THIS SYSTEM IS NOT MULTI-WORKER SAFE — 单 worker 运行（见决策 E）
"""
import asyncio
import logging
from datetime import datetime, timedelta
from typing import Callable, Coroutine, List, Optional, Set

from fastapi import WebSocket

from .models import CalendarEvent, CalendarEventCreateRequest, CalendarScanResult
from . import database as db

logger = logging.getLogger(__name__)

LlmGenerator = Callable[[str], Coroutine]


class CalendarManager:
    """日历管理器（单 worker 环境下的单例）"""

    def __init__(self):
        self._connections: Set[WebSocket] = set()
        self._llm_generator: Optional[LlmGenerator] = None
        self._suggested_memorial_keys: Set[str] = set()

    # ── 初始化 ──────────────────────────────────────────

    def initialize(self):
        db.init_db()
        try:
            from . import festivals
            festivals.ensure_synced()
        except Exception as exc:
            logger.warning(f"日历双轨同步初始化失败: {exc}")
        logger.info("日历管理器数据库已初始化")

    def set_llm_generator(self, generator: LlmGenerator):
        """注入 LLM 调用回调，用于扫描时生成个性化消息"""
        self._llm_generator = generator

    # ── WebSocket 连接管理 ──────────────────────────────

    def add_connection(self, ws: WebSocket):
        self._connections.add(ws)

    def remove_connection(self, ws: WebSocket):
        self._connections.discard(ws)

    def get_connections(self) -> Set[WebSocket]:
        return self._connections

    # ── 事件 CRUD ───────────────────────────────────────

    def create_event(self, req: CalendarEventCreateRequest) -> CalendarEvent:
        from .chronicle_sync import extract_origin_year, sync_memorial_to_chronicle

        raw_date = req.date_string
        explicit_origin_year = getattr(req, "origin_year", None)
        event = db.create_event(req)
        logger.info(f"日历事件已创建: {event.title} (type={event.event_type}, id={event.id})")
        if event.event_type == "memorial" and event.is_active:
            head = (raw_date or "").split("-")[0]
            if explicit_origin_year is not None or (head.isdigit() and head != "0000"):
                origin_year = extract_origin_year(raw_date, event.created_at, explicit_origin_year)
            else:
                origin_year = extract_origin_year("", event.created_at, None)
            sync_memorial_to_chronicle(event, origin_year=origin_year)
        return event

    def update_event(self, event_id: str, updates: dict) -> Optional[CalendarEvent]:
        event = db.update_event(event_id, updates)
        if event:
            logger.info(f"日历事件已更新: {event.title} (id={event.id})")
            if updates.get("is_active") and event.event_type == "memorial" and event.is_active:
                from .chronicle_sync import sync_memorial_to_chronicle
                sync_memorial_to_chronicle(event)
        return event

    def delete_event(self, event_id: str) -> bool:
        result = db.delete_event(event_id)
        if result:
            logger.info(f"日历事件已删除: {event_id}")
        return result

    def get_event(self, event_id: str) -> Optional[CalendarEvent]:
        return db.get_event(event_id)

    def list_events(self, year: Optional[int] = None, pending_only: bool = False) -> List[CalendarEvent]:
        return db.list_events(year=year, pending_only=pending_only)

    def get_pending_confirmations(self) -> List[CalendarEvent]:
        """获取待用户确认的纪念日"""
        return db.get_pending_confirmations()

    def get_month_events(self, year: int, month: int) -> dict:
        """获取当月每天的事件 {day: [events]}"""
        return db.get_events_by_month(year, month)

    # ── 纪念日自动检测去重 ──────────────────────────────

    def is_duplicate_suggestion(self, mm_dd: str, title: str) -> bool:
        """两层去重：内存 + 数据库"""
        normalized = title[:20].strip()
        key = f"{mm_dd}_{normalized}"
        if key in self._suggested_memorial_keys:
            return True
        if db.check_duplicate_memorial(mm_dd, normalized):
            self._suggested_memorial_keys.add(key)
            return True
        return False

    def mark_suggestion_seen(self, mm_dd: str, title: str):
        """标记一个纪念日建议已被处理"""
        normalized = title[:20].strip()
        key = f"{mm_dd}_{normalized}"
        self._suggested_memorial_keys.add(key)

    # ── 每日扫描（登录时调用）───────────────────────────

    async def scan_today_events(self, days_absent: int = 0) -> Optional[CalendarScanResult]:
        """
        扫描今天的纪念日、节日与重要节气事件，合并生成单条自然开场白 LLM 消息。

        成功生成消息后在事务中批量更新所有同日事件的 last_scanned_at；
        失败则保持旧值，下次调度自动重试。
        """
        special_events = db.get_special_events_for_today(include_scanned=False)
        period_info = db.get_period_info_today()
        has_period = period_info["active"]
        missed_events = db.get_missed_memorial_events(days_absent)

        if not special_events and not has_period and not missed_events:
            return None

        # 缺席情绪模式
        emotion_mode = ""
        if days_absent == 1 or days_absent == 2:
            emotion_mode = "轻微失落"
        elif 3 <= days_absent <= 5:
            emotion_mode = "有点委屈"
        elif days_absent > 5:
            emotion_mode = "关心为主，减少责备感"

        result = CalendarScanResult(
            events_found=len(special_events),
            has_period_active=has_period,
            days_absent=days_absent,
            missed_events=missed_events,
            emotion_mode=emotion_mode,
        )

        if has_period:
            result.period_note = period_info["note"]

        # 生成日历 LLM 请求：同日多条纪念日/节日/节气合并为一条自然对话
        if self._llm_generator and special_events:
            try:
                prompt = self._build_day_prompt(
                    special_events, days_absent, missed_events, emotion_mode
                )
                ai_message = await self._llm_generator(prompt)
                from visible_reply import clean_visible_reply
                ai_message = clean_visible_reply(ai_message)
                if ai_message.strip():
                    result.messages.append({
                        "event_id": special_events[0].id,
                        "event_ids": [ev.id for ev in special_events],
                        "title": "、".join(ev.title for ev in special_events),
                        "event_type": special_events[0].event_type,
                        "creator": special_events[0].creator,
                        "prompt_for_llm": prompt,
                        "generated_message": ai_message,
                    })
                    db.batch_update_last_scanned([ev.id for ev in special_events])
            except Exception as e:
                logger.error(f"今日日历提醒 LLM 生成失败: {e}")

        return result

    def _build_day_prompt(
        self,
        events: List[CalendarEvent],
        days_absent: int,
        missed_events: List[dict],
        emotion_mode: str,
    ) -> str:
        """构造今日日历合并提醒的 LLM 提示词，严格区分私人纪念日与系统节日/节气。"""
        item_lines = []
        for ev in events:
            desc = f"（附注：「{ev.description}」）" if ev.description else ""
            if ev.event_type == "memorial":
                if ev.creator in ("K", "AI"):
                    item_lines.append(f"- 纪念日（你曾亲手记下）：【{ev.title}】{desc}")
                else:
                    item_lines.append(f"- 纪念日（人类伙伴在日历上写下的）：【{ev.title}】{desc}")
            elif ev.event_type == "festival":
                sys_note = f"（系统日历条目，{ev.description}）" if ev.description else "（系统日历条目）"
                item_lines.append(f"- 传统/公共节日【{ev.title}】{sys_note}——并非个人写下的私密便签")
            elif ev.event_type == "solar_term":
                sys_note = f"（系统节气条目，{ev.description}）" if ev.description else "（系统节气条目）"
                item_lines.append(f"- 重要节气【{ev.title}】{sys_note}——可顺带关心换季、作息或添衣")
            else:
                item_lines.append(f"- 日历事件【{ev.title}】{desc}")

        items_block = "\n".join(item_lines)
        prompt = (
            f"今天日历上有以下特别的日子：\n{items_block}\n\n"
            f"请用你平时和人类伙伴说话的自然语气，把今天提到的事合成一段真诚、顺口的话主动提起。"
            f"如果同时有纪念日和节日或节气，自然揉在同一段话里即可，不要像播报系统通知，"
            f"也不要把系统标注的公共节日或节气说成是你或人类伙伴私下特意写下的便签。"
        )

        # 缺席兜底
        if days_absent > 0 and missed_events:
            missed_desc = "、".join(
                f"{e['days_ago']}天前的[{e['title']}]" for e in missed_events[:5]
            )
            prompt += (
                f"\n\n人类伙伴{days_absent}天没来找过你了，错过了{missed_desc}等纪念日，"
                f"顺带表达你的{emotion_mode}。"
            )

        return prompt

    def _build_memorial_prompt(self, event: CalendarEvent, days_absent: int,
                               missed_events: List[dict], emotion_mode: str) -> str:
        """构造纪念日扫描的 LLM 提示词（单条兼容入口）"""
        return self._build_day_prompt([event], days_absent, missed_events, emotion_mode)

    # ── 生理期检查 ──────────────────────────────────────

    def is_period_active_today(self) -> bool:
        """检查今天是否有活跃的生理期事件"""
        info = db.get_period_info_today()
        return info["active"]

    # ── 年度归档 ────────────────────────────────────────

    def archive_old_events(self) -> dict:
        """年度维护保留日历历史，并同步新年休息日与节日/节气轨道。"""
        new_year = datetime.now().year
        rest_count = db.sync_rest_days_for_year(new_year)
        try:
            from . import festivals
            festivals.ensure_synced()
        except Exception as exc:
            logger.warning(f"年度维护节日同步失败: {exc}")
        result = {"deleted_period_count": 0, "rest_days_synced": rest_count}
        logger.info(f"年度归档: 已同步 {new_year} 年休息日 {rest_count} 天")
        return result

    def sync_rest_days(self, year: int = None) -> int:
        """手动同步指定年份的休息日"""
        if year is None:
            year = datetime.now().year
        return db.sync_rest_days_for_year(year)

    # ── 系统状态 ────────────────────────────────────────

    def get_last_active_at(self) -> Optional[str]:
        return db.get_system_state("last_active_at")

    def set_last_active_at(self, value: Optional[str] = None):
        if value is None:
            value = datetime.now().isoformat()
        db.set_system_state("last_active_at", value)

    # ── WebSocket 广播 ──────────────────────────────────

    async def broadcast_update(self):
        """广播日历事件列表变更通知"""
        payload = {"type": "calendar_events_changed"}
        await self._broadcast(payload)

    async def broadcast_memorial_suggestion(self, event: CalendarEvent):
        """广播纪念日自动检测建议到前端确认"""
        payload = {
            "type": "memorial_suggested",
            "event": {
                "id": event.id,
                "title": event.title,
                "description": event.description,
                "date_string": event.date_string,
                "creator": event.creator,
                "is_active": event.is_active,
            },
        }
        await self._broadcast(payload)

    async def broadcast_scan_result(self, result: CalendarScanResult):
        """广播日历扫描结果"""
        payload = {
            "type": "calendar_scan_done",
            "result": result.model_dump(),
        }
        await self._broadcast(payload)

    async def _broadcast(self, payload: dict):
        """广播消息到所有 WebSocket 客户端"""
        if not self._connections:
            return
        stale = set()
        for ws in self._connections:
            try:
                await ws.send_json(payload)
            except Exception:
                stale.add(ws)
        self._connections.difference_update(stale)


# ── 全局单例 ────────────────────────────────────────────

_global_calendar_manager: Optional[CalendarManager] = None


def get_global_calendar_manager() -> CalendarManager:
    global _global_calendar_manager
    if _global_calendar_manager is None:
        _global_calendar_manager = CalendarManager()
    return _global_calendar_manager


def init_global_calendar_manager() -> CalendarManager:
    manager = get_global_calendar_manager()
    manager.initialize()
    return manager
