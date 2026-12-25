"""
日历纪念日/节日/节气主动提醒调度器

职责：
1. 默认 00:00 触发当天未提醒事件合并提醒（纪念日 + 节日 + 重要节气）；
2. 状态感知延期（非死等固定小时）：若用户离线、睡眠、勿扰模式、日结/约定进行中、
   正在执行其他前台活动（body admission busy），或哨兵 10 分钟内刚推送过，则自动顺延，每 15 分钟重检；
3. 后端启动 8 秒后、前端日历 WS 接入 3 秒后、每日 06:00 维护时自动补检；
4. 发送成功后记录时间戳（monotonic），促使感知哨兵在 15 分钟内退让错峰。
"""
import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from . import database as db
from .manager import get_global_calendar_manager

logger = logging.getLogger(__name__)

DeliverCallback = Callable[[Any], Awaitable[None]]
BusyPredicate = Callable[[], bool]
OnlineCountGetter = Callable[[], int]


class CalendarReminderScheduler:
    """日历特殊日期提醒的统一投递与顺延协调器。"""

    def __init__(
        self,
        *,
        recheck_interval: float = 900.0,
        startup_delay: float = 8.0,
        ws_delay: float = 3.0,
        failure_backoff: float = 1800.0,
        sentinel_cooldown: float = 600.0,
    ):
        self._recheck_interval = recheck_interval
        self._startup_delay = startup_delay
        self._ws_delay = ws_delay
        self._failure_backoff = failure_backoff
        self._sentinel_cooldown = sentinel_cooldown

        self._deliver_callback: Optional[DeliverCallback] = None
        self._is_day_end_busy: Optional[BusyPredicate] = None
        self._get_online_count: Optional[OnlineCountGetter] = None

        self._lock: Optional[asyncio.Lock] = None
        self._lock_loop: Optional[asyncio.AbstractEventLoop] = None
        self._last_failure_at: Optional[float] = None

        self._startup_task: Optional[asyncio.Task] = None
        self._recheck_task: Optional[asyncio.Task] = None
        self._ws_task: Optional[asyncio.Task] = None

    def configure(
        self,
        *,
        deliver_callback: Optional[DeliverCallback] = None,
        is_day_end_busy: Optional[BusyPredicate] = None,
        get_online_count: Optional[OnlineCountGetter] = None,
    ) -> None:
        if deliver_callback is not None:
            self._deliver_callback = deliver_callback
        if is_day_end_busy is not None:
            self._is_day_end_busy = is_day_end_busy
        if get_online_count is not None:
            self._get_online_count = get_online_count

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not loop:
            self._lock = asyncio.Lock()
            self._lock_loop = loop
        return self._lock

    def check_delivery_readiness(self) -> Tuple[bool, str]:
        """检查此刻是否适合主动发送日历纪念日/节日提醒。"""
        try:
            import shared_state

            if shared_state.should_suppress_proactive():
                return False, "dnd"
        except Exception:
            return False, "state_unavailable"

        try:
            from wander_manager.user_status import UserStatus, get_user_status

            if get_user_status() == UserStatus.SLEEPING:
                return False, "sleeping"
        except Exception:
            pass

        try:
            from conversation_covenant import get_conversation_covenant_service

            cov = get_conversation_covenant_service().snapshot_sync()
            if cov.get("active"):
                return False, "day_end_covenant"
        except Exception:
            pass

        if self._is_day_end_busy:
            try:
                if self._is_day_end_busy():
                    return False, "day_end_running"
            except Exception:
                pass

        try:
            import body_admission as focus

            if focus.busy():
                return False, "focus_busy"
        except Exception:
            pass

        online_count = 0
        if self._get_online_count is not None:
            try:
                online_count = int(self._get_online_count())
            except Exception:
                online_count = 0
        else:
            try:
                online_count = len(get_global_calendar_manager()._connections)
            except Exception:
                online_count = 0
        if online_count <= 0:
            return False, "offline"

        try:
            import shared_state

            sentinel_age = shared_state.get_last_sentinel_push_age()
            if sentinel_age is not None and sentinel_age < self._sentinel_cooldown:
                return False, "sentinel_cooldown"
        except Exception:
            pass

        return True, "ready"

    async def maybe_deliver_today_reminders(
        self,
        trigger: str = "manual",
        *,
        ignore_backoff: bool = False,
    ) -> Dict[str, Any]:
        """若今日有未提醒事件且当前状态适宜，则合并生成并发出提醒。"""
        async with self._get_lock():
            pending = db.get_special_events_for_today(include_scanned=False)
            if not pending:
                return {"status": "no_events", "trigger": trigger}

            if (
                not ignore_backoff
                and self._last_failure_at is not None
                and (time.monotonic() - self._last_failure_at) < self._failure_backoff
            ):
                return {"status": "backoff", "trigger": trigger, "events": len(pending)}

            ready, reason = self.check_delivery_readiness()
            if not ready:
                logger.info(
                    "日历今日提醒顺延 [%s]: reason=%s (待提醒 %d 项)",
                    trigger,
                    reason,
                    len(pending),
                )
                return {
                    "status": "deferred",
                    "reason": reason,
                    "trigger": trigger,
                    "events": len(pending),
                }

            lease = None
            focus_mod = None
            try:
                import body_admission as _focus

                focus_mod = _focus
                lease = focus_mod.enter_work()
            except RuntimeError:
                return {
                    "status": "deferred",
                    "reason": "focus_busy",
                    "trigger": trigger,
                    "events": len(pending),
                }
            except Exception:
                focus_mod = None

            try:
                cal_mgr = get_global_calendar_manager()
                scan_result = await cal_mgr.scan_today_events(days_absent=0)
                if scan_result and scan_result.messages:
                    if self._deliver_callback is not None:
                        await self._deliver_callback(scan_result)
                    else:
                        await cal_mgr.broadcast_scan_result(scan_result)
                    try:
                        import shared_state

                        shared_state.set_last_calendar_reminder_at()
                    except Exception:
                        pass
                    self._last_failure_at = None
                    return {
                        "status": "delivered",
                        "count": len(scan_result.messages),
                        "trigger": trigger,
                    }
                self._last_failure_at = time.monotonic()
                return {"status": "empty_retry_later", "trigger": trigger}
            except Exception as exc:
                self._last_failure_at = time.monotonic()
                logger.warning("日历今日提醒投递失败 [%s]: %s", trigger, exc)
                return {"status": "failed", "error": str(exc), "trigger": trigger}
            finally:
                if focus_mod is not None and lease is not None:
                    focus_mod.leave_work(lease)

    async def _run_delayed_check(self, delay: float, trigger: str) -> None:
        try:
            if delay > 0:
                await asyncio.sleep(delay)
            await self.maybe_deliver_today_reminders(trigger)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("日历提醒延迟检查异常 [%s]: %s", trigger, exc)

    async def _recheck_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(self._recheck_interval)
                try:
                    await self.maybe_deliver_today_reminders("recheck_15m")
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("日历提醒周期重检异常: %s", exc)
        except asyncio.CancelledError:
            pass

    def start_background_tasks(self, loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
        target_loop = loop or asyncio.get_running_loop()
        if self._startup_task is None or self._startup_task.done():
            self._startup_task = target_loop.create_task(
                self._run_delayed_check(self._startup_delay, "startup")
            )
        if self._recheck_task is None or self._recheck_task.done():
            self._recheck_task = target_loop.create_task(self._recheck_loop())

    def schedule_ws_connect_check(self) -> None:
        """前端日历 WebSocket 接入后延迟 3 秒防抖补检。"""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._ws_task is not None and not self._ws_task.done():
            return
        self._ws_task = loop.create_task(
            self._run_delayed_check(self._ws_delay, "ws_connect")
        )

    async def stop_background_tasks(self) -> None:
        tasks = [
            t for t in (self._startup_task, self._recheck_task, self._ws_task)
            if t is not None and not t.done()
        ]
        for t in tasks:
            t.cancel()
        for t in tasks:
            try:
                await asyncio.wait_for(t, timeout=2.0)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass
        self._startup_task = None
        self._recheck_task = None
        self._ws_task = None


_scheduler = CalendarReminderScheduler()


def configure(**kwargs) -> None:
    _scheduler.configure(**kwargs)


def check_delivery_readiness() -> Tuple[bool, str]:
    return _scheduler.check_delivery_readiness()


async def maybe_deliver_today_reminders(
    trigger: str = "manual",
    *,
    ignore_backoff: bool = False,
) -> Dict[str, Any]:
    return await _scheduler.maybe_deliver_today_reminders(
        trigger=trigger, ignore_backoff=ignore_backoff
    )


def start_background_tasks(loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
    _scheduler.start_background_tasks(loop=loop)


def schedule_ws_connect_check() -> None:
    _scheduler.schedule_ws_connect_check()


async def stop_background_tasks() -> None:
    await _scheduler.stop_background_tasks()
