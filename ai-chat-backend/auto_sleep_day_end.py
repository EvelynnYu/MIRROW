"""Automatic sleep-detected day-end trigger with reversible buffer and mobile notice."""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
from datetime import datetime, timedelta
from typing import Any, Optional

from conversation_covenant import is_within_window

logger = logging.getLogger(__name__)

AUTO_SLEEP_SETTING_KEY = "auto_sleep_day_end"

DEFAULT_AUTO_SLEEP_SETTINGS: dict[str, Any] = {
    "enabled": False,
    "start_time": "22:30",
    "end_time": "05:00",
    "band_sleep_minutes": 15,
    "band_quiet_minutes": 20,
    "fallback_quiet_minutes": 60,
    "buffer_minutes": 10,
    "notify_mobile": True,
}

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_PASSIVE_PHONE_PACKAGES = frozenset({
    "com.android.systemui",
    "com.oplus.launcher",
    "com.android.launcher",
    "com.android.launcher3",
})
_ACTIVE_MANUAL_STATUSES = frozenset({"bathing", "gaming", "coding", "eating", "other"})
_COOLDOWN_MINUTES = 15
_RECENT_STEPS_WINDOW_SECONDS = 20 * 60
_RECENT_STEPS_THRESHOLD = 15


def _parse_int(value: Any, *, field_name: str, minimum: int, maximum: int, allow_zero: bool = False) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} 不能为布尔值")
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} 必须是整数") from None
    if isinstance(value, float) and not value.is_integer():
        raise ValueError(f"{field_name} 必须是整数")
    if allow_zero and parsed == 0:
        return 0
    if parsed < minimum or parsed > maximum:
        if allow_zero:
            raise ValueError(f"{field_name} 需为 0 或 {minimum}–{maximum} 分钟")
        raise ValueError(f"{field_name} 需在 {minimum}–{maximum} 分钟之间")
    return parsed


def validate_auto_sleep_settings(raw: Any) -> dict[str, Any]:
    """Validate and normalize user-submitted auto sleep day-end settings."""
    if not isinstance(raw, dict):
        raise ValueError("自动入睡日结设置格式错误")

    enabled = raw.get("enabled", DEFAULT_AUTO_SLEEP_SETTINGS["enabled"])
    if not isinstance(enabled, bool):
        raise ValueError("enabled 必须是布尔值")

    notify_mobile = raw.get("notify_mobile", DEFAULT_AUTO_SLEEP_SETTINGS["notify_mobile"])
    if not isinstance(notify_mobile, bool):
        raise ValueError("notify_mobile 必须是布尔值")

    start_time = str(raw.get("start_time", DEFAULT_AUTO_SLEEP_SETTINGS["start_time"]) or "").strip()
    end_time = str(raw.get("end_time", DEFAULT_AUTO_SLEEP_SETTINGS["end_time"]) or "").strip()
    if not _HHMM_RE.match(start_time) or not _HHMM_RE.match(end_time):
        raise ValueError("夜间识别时段需使用 HH:MM（24小时制）")

    band_sleep_minutes = _parse_int(
        raw.get("band_sleep_minutes", DEFAULT_AUTO_SLEEP_SETTINGS["band_sleep_minutes"]),
        field_name="band_sleep_minutes",
        minimum=5,
        maximum=120,
    )
    band_quiet_minutes = _parse_int(
        raw.get("band_quiet_minutes", DEFAULT_AUTO_SLEEP_SETTINGS["band_quiet_minutes"]),
        field_name="band_quiet_minutes",
        minimum=5,
        maximum=120,
    )
    fallback_quiet_minutes = _parse_int(
        raw.get("fallback_quiet_minutes", DEFAULT_AUTO_SLEEP_SETTINGS["fallback_quiet_minutes"]),
        field_name="fallback_quiet_minutes",
        minimum=15,
        maximum=240,
        allow_zero=True,
    )
    buffer_minutes = _parse_int(
        raw.get("buffer_minutes", DEFAULT_AUTO_SLEEP_SETTINGS["buffer_minutes"]),
        field_name="buffer_minutes",
        minimum=1,
        maximum=60,
    )

    return {
        "enabled": enabled,
        "start_time": start_time,
        "end_time": end_time,
        "band_sleep_minutes": band_sleep_minutes,
        "band_quiet_minutes": band_quiet_minutes,
        "fallback_quiet_minutes": fallback_quiet_minutes,
        "buffer_minutes": buffer_minutes,
        "notify_mobile": notify_mobile,
    }


def normalize_auto_sleep_settings(raw: Any) -> dict[str, Any]:
    """Tolerantly normalize stored settings, falling back per field on malformed values."""
    if not isinstance(raw, dict):
        return dict(DEFAULT_AUTO_SLEEP_SETTINGS)
    out = dict(DEFAULT_AUTO_SLEEP_SETTINGS)
    if isinstance(raw.get("enabled"), bool):
        out["enabled"] = raw["enabled"]
    if isinstance(raw.get("notify_mobile"), bool):
        out["notify_mobile"] = raw["notify_mobile"]
    for key in ("start_time", "end_time"):
        val = str(raw.get(key) or "").strip()
        if _HHMM_RE.match(val):
            out[key] = val
    for key, lo, hi, allow_zero in (
        ("band_sleep_minutes", 5, 120, False),
        ("band_quiet_minutes", 5, 120, False),
        ("fallback_quiet_minutes", 15, 240, True),
        ("buffer_minutes", 1, 60, False),
    ):
        if key in raw:
            try:
                out[key] = _parse_int(raw[key], field_name=key, minimum=lo, maximum=hi, allow_zero=allow_zero)
            except ValueError:
                pass
    return out


def get_auto_sleep_settings() -> dict[str, Any]:
    """Read current normalized auto sleep day-end settings."""
    try:
        from settings_manager import get_setting
        return normalize_auto_sleep_settings(get_setting(AUTO_SLEEP_SETTING_KEY))
    except Exception:
        return dict(DEFAULT_AUTO_SLEEP_SETTINGS)


def _to_local_naive(dt: datetime) -> datetime:
    if dt.tzinfo is not None:
        return dt.astimezone().replace(tzinfo=None)
    return dt


def _field_fresh(snapshot: Any, key: str, max_age_seconds: float, now: datetime) -> bool:
    field_ts = getattr(snapshot, "field_ts", None) or {}
    raw_ts = field_ts.get(key)
    if not raw_ts:
        return False
    try:
        parsed = datetime.fromisoformat(str(raw_ts))
    except (TypeError, ValueError):
        return False
    age = (_to_local_naive(now) - _to_local_naive(parsed)).total_seconds()
    return age <= float(max_age_seconds)


class AutoSleepMonitor:
    """Stateful sleep-onset evaluator running on Sentinel snapshots."""

    def __init__(self) -> None:
        self.quiet_since: Optional[datetime] = None
        self.cooldown_until: Optional[datetime] = None
        self.last_evaluation: dict[str, Any] = {}

    def reset(self) -> None:
        self.quiet_since = None
        self.cooldown_until = None
        self.last_evaluation = {}

    def evaluate(
        self,
        snapshot: Any,
        *,
        now: datetime,
        settings: dict[str, Any],
        last_chat_at: Optional[datetime],
        has_active_topic: bool,
        active_session_id: str,
        covenant_state: dict[str, Any],
        overnight_closed: bool,
        band_sleep: Optional[dict[str, Any]],
        recent_band_steps: int,
        confirmed_pc_idle: Optional[float],
    ) -> dict[str, Any]:
        """Evaluate one snapshot and decide whether to activate or cancel auto-sleep close."""
        now_local = _to_local_naive(now)

        # A. Active activity detection (shared by cancellation and quiet reset)
        current_app_fresh = _field_fresh(snapshot, "current_app", 300, now_local)
        phone_screen_on = current_app_fresh and getattr(snapshot, "mobile_screen_on", None) is True
        pkg = str(getattr(snapshot, "mobile_app_package", None) or "").strip()
        phone_content_active = phone_screen_on and bool(pkg) and pkg not in _PASSIVE_PHONE_PACKAGES

        phone_screen_explicitly_off = (
            (_field_fresh(snapshot, "current_app", 600, now_local) and getattr(snapshot, "mobile_screen_on", None) is False)
            or (
                _field_fresh(snapshot, "sensor", 600, now_local)
                and getattr(snapshot, "phone_screen", None) == "off"
                and not phone_screen_on
            )
        )
        pc_confirmed_active = confirmed_pc_idle is not None and float(confirmed_pc_idle) < 120.0
        user_status = str(getattr(snapshot, "user_status", "") or "").strip().lower()
        active_manual_status = user_status in _ACTIVE_MANUAL_STATUSES

        # Location gates (computed before early returns for observability)
        at_home = _field_fresh(snapshot, "wifi", 300, now_local) and getattr(snapshot, "wifi_is_home", None) is True
        at_indoor_place = (
            _field_fresh(snapshot, "gps_place", 1800, now_local)
            and getattr(snapshot, "location_environment", None) == "indoor"
        )
        on_any_wifi = _field_fresh(snapshot, "wifi", 300, now_local) and getattr(snapshot, "wifi_connected", None) is True
        explicit_outdoor = (
            _field_fresh(snapshot, "gps_place", 1800, now_local)
            and getattr(snapshot, "location_environment", None) == "outdoor"
        )
        location_ok_band = at_home or at_indoor_place or (on_any_wifi and not explicit_outdoor)
        location_ok_fallback = at_home or at_indoor_place

        def _finish(action: str, channel: str = "", reason: str = "", quiet_minutes: float = 0.0) -> dict[str, Any]:
            result = {
                "action": action,
                "channel": channel,
                "reason": reason,
                "quiet_minutes": round(quiet_minutes, 1),
                "location_ok_band": location_ok_band,
                "location_ok_fallback": location_ok_fallback,
                "evaluated_at": now_local.isoformat(timespec="seconds"),
            }
            self.last_evaluation = result
            return result

        # B. Active auto-sleep buffer cancellation check
        if covenant_state.get("active") and covenant_state.get("reservation_kind") == "auto_sleep":
            cancel_reason = ""
            if phone_content_active:
                cancel_reason = "检测到手机亮屏使用应用"
            elif pc_confirmed_active:
                cancel_reason = "检测到电脑真人键鼠活动"
            elif active_manual_status:
                cancel_reason = f"检测到手动清醒状态({user_status})"
            if cancel_reason:
                self.quiet_since = None
                self.cooldown_until = now_local + timedelta(minutes=_COOLDOWN_MINUTES)
                return _finish("cancel", reason=cancel_reason)
            return _finish("none", reason="自动入睡缓冲期等待中")

        # C. Update continuous quiet timer
        raw_pc_idle = getattr(snapshot, "input_idle_seconds", None)
        pc_quiet = (
            not pc_confirmed_active
            and (raw_pc_idle is None or float(raw_pc_idle) >= 300.0)
            and getattr(snapshot, "screen_active", None) is not True
        )

        if phone_screen_on or active_manual_status or pc_confirmed_active or recent_band_steps >= _RECENT_STEPS_THRESHOLD:
            self.quiet_since = None
            return _finish("none", reason="存在近期活动或清醒状态")

        if phone_screen_explicitly_off and (not at_home or pc_quiet):
            if self.quiet_since is None:
                self.quiet_since = now_local
            quiet_minutes = max(0.0, (now_local - self.quiet_since).total_seconds() / 60.0)
        else:
            # Cannot prove phone screen off (e.g. relay offline) or home PC still active.
            self.quiet_since = None
            return _finish("none", reason="手机灭屏未确认或居家设备未静默")

        # D. Auto-activation admission gates
        if not settings.get("enabled"):
            return _finish("none", reason="自动入睡日结已关闭", quiet_minutes=quiet_minutes)
        if not has_active_topic or not active_session_id:
            return _finish("none", reason="当前无活跃话题", quiet_minutes=quiet_minutes)
        if covenant_state.get("active"):
            return _finish("none", reason="已有结束预约", quiet_minutes=quiet_minutes)
        if overnight_closed:
            return _finish("none", reason="当晚已完成闭日", quiet_minutes=quiet_minutes)
        if not is_within_window(now_local, settings["start_time"], settings["end_time"]):
            return _finish("none", reason="不在夜间识别时段内", quiet_minutes=quiet_minutes)
        if self.cooldown_until is not None and now_local < self.cooldown_until:
            return _finish("none", reason="撤销后冷却期内", quiet_minutes=quiet_minutes)

        if last_chat_at is not None:
            chat_quiet_minutes = max(0.0, (now_local - _to_local_naive(last_chat_at)).total_seconds() / 60.0)
        else:
            chat_quiet_minutes = float("inf")

        # Primary channel: Mi Band continuous sleep
        if (
            location_ok_band
            and band_sleep is not None
            and int(band_sleep.get("minutes") or 0) >= int(settings["band_sleep_minutes"])
            and recent_band_steps < _RECENT_STEPS_THRESHOLD
            and quiet_minutes >= float(settings["band_quiet_minutes"])
            and chat_quiet_minutes >= float(settings["band_quiet_minutes"])
        ):
            reason = f"手环连续睡眠{int(band_sleep['minutes'])}分钟且设备静默{int(quiet_minutes)}分钟"
            return _finish("activate", channel="band_sleep", reason=reason, quiet_minutes=quiet_minutes)

        # Fallback channel: prolonged indoor quiet when band is not worn/charging
        fallback_min = int(settings["fallback_quiet_minutes"])
        if (
            fallback_min > 0
            and location_ok_fallback
            and recent_band_steps < _RECENT_STEPS_THRESHOLD
            and quiet_minutes >= float(fallback_min)
            and chat_quiet_minutes >= float(fallback_min)
        ):
            reason = f"室内设备持续静默{int(quiet_minutes)}分钟"
            return _finish("activate", channel="quiet_fallback", reason=reason, quiet_minutes=quiet_minutes)

        return _finish("none", reason="尚未达到入睡触发阈值", quiet_minutes=quiet_minutes)


_monitor: Optional[AutoSleepMonitor] = None


def get_auto_sleep_monitor() -> AutoSleepMonitor:
    global _monitor
    if _monitor is None:
        _monitor = AutoSleepMonitor()
    return _monitor


def _list_active_topic_rows() -> list[dict[str, Any]]:
    try:
        from event_chronicle import get_global_chronicle
        chronicle = get_global_chronicle()
        db_path = getattr(chronicle, "db_path", None)
        if not db_path:
            return []
        with sqlite3.connect(db_path, timeout=5) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT session_id, start_time, last_activity_time FROM topic_state WHERE is_active = 1"
            ).fetchall()
            return [dict(row) for row in rows]
    except Exception:
        return []


def _select_active_session_sync(now: Optional[datetime] = None) -> tuple[str, str]:
    """Return ``(session_id, start_time)`` for the primary active topic if any."""
    rows = _list_active_topic_rows()
    if not rows:
        return "", ""
    try:
        from shared_state import get_latest_session_id
        latest_id = get_latest_session_id() or ""
    except Exception:
        latest_id = ""
    if latest_id:
        for row in rows:
            if row.get("session_id") == latest_id:
                return str(row["session_id"]), str(row.get("start_time") or "")
    rows_sorted = sorted(rows, key=lambda r: str(r.get("last_activity_time") or r.get("start_time") or ""), reverse=True)
    best = rows_sorted[0]
    return str(best.get("session_id") or ""), str(best.get("start_time") or "")


async def send_auto_sleep_mobile_notice(
    *,
    session_id: str,
    deadline_epoch: Optional[float],
    buffer_minutes: int,
    deferred_to_midnight: bool,
    channel: str,
) -> bool:
    """Push a native phone notification when the auto-sleep day-end buffer begins."""
    try:
        from shared_state import get_mobile_relay_callback
        relay = get_mobile_relay_callback()
    except Exception:
        relay = None
    if not relay:
        logger.debug("自动入睡手机通知跳过：手机中继未连接")
        return False

    channel_label = "手环睡眠监测" if channel == "band_sleep" else "室内长静默兜底"
    if deferred_to_midnight:
        body = f"检测到你可能已入睡（{channel_label}），已预约 00:00 自动开启今日日结。发消息或亮屏使用手机可取消。"
    else:
        if deadline_epoch:
            deadline_hhmm = datetime.fromtimestamp(float(deadline_epoch)).strftime("%H:%M")
        else:
            deadline_hhmm = (datetime.now() + timedelta(minutes=buffer_minutes)).strftime("%H:%M")
        body = (
            f"检测到你可能已入睡（{channel_label}），将于 {deadline_hhmm}"
            f"（约{buffer_minutes}分钟后）自动开启今日日结。发消息或亮屏使用手机可取消。"
        )
    epoch_part = int(deadline_epoch or datetime.now().timestamp())
    payload = {
        "title": "MIRROW 自动日结提醒",
        "body": body,
        "delivery_id": f"auto_sleep_{session_id}_{epoch_part}",
    }
    try:
        res = await asyncio.wait_for(relay(payload["delivery_id"], "mobile_notify", payload), timeout=8.0)
        ok = isinstance(res, dict) and bool(res.get("success", True))
        if ok:
            logger.info("已发送自动入睡缓冲期手机通知: session=%s channel=%s", session_id[:20], channel)
        return ok
    except Exception as exc:
        logger.warning("发送自动入睡手机通知失败（非致命）: %s", exc)
        return False


async def evaluate_and_apply_auto_sleep_tick(snapshot: Any) -> dict[str, Any]:
    """Run one Sentinel tick evaluation and apply activate/cancel via ConversationCovenantService."""
    from conversation_covenant import get_conversation_covenant_service
    from daily_close import overnight_already_closed
    from miband.store import recent_continuous_sleep, recent_steps_since
    from silicon_perception.collection.raw_input_origin import get_input_origin_tracker

    now = datetime.now()
    now_epoch = now.timestamp()
    settings = get_auto_sleep_settings()

    session_id = ""
    try:
        from shared_state import get_latest_session_id
        session_id = get_latest_session_id() or ""
    except Exception:
        session_id = ""

    has_active_topic = False
    if session_id:
        try:
            from summary import topic_state_machine
            t_status = await topic_state_machine.get_topic_status(session_id)
            has_active_topic = bool(t_status and t_status.get("is_active"))
        except Exception:
            has_active_topic = False
    if not has_active_topic:
        fallback_sid, _ = await asyncio.to_thread(_select_active_session_sync, now)
        if fallback_sid:
            session_id = fallback_sid
            has_active_topic = True

    covenant = get_conversation_covenant_service()
    covenant_state = covenant.snapshot_sync()

    overnight_closed = False
    if session_id:
        try:
            overnight_closed = await asyncio.to_thread(overnight_already_closed, session_id, now)
        except Exception:
            overnight_closed = False

    last_chat_at = None
    try:
        from shared_state import get_last_private_chat_time
        last_chat_at = get_last_private_chat_time()
    except Exception:
        last_chat_at = None

    band_sleep = None
    recent_steps = 0
    try:
        band_sleep = await asyncio.to_thread(
            recent_continuous_sleep,
            now=now_epoch,
            min_minutes=int(settings["band_sleep_minutes"]),
        )
        recent_steps = await asyncio.to_thread(
            recent_steps_since,
            now_epoch - _RECENT_STEPS_WINDOW_SECONDS,
            now_epoch,
        )
    except Exception:
        pass

    confirmed_pc_idle = None
    try:
        confirmed_pc_idle = get_input_origin_tracker().snapshot().confirmed_physical_input_idle
    except Exception:
        confirmed_pc_idle = None

    monitor = get_auto_sleep_monitor()
    decision = monitor.evaluate(
        snapshot,
        now=now,
        settings=settings,
        last_chat_at=last_chat_at,
        has_active_topic=has_active_topic,
        active_session_id=session_id,
        covenant_state=covenant_state,
        overnight_closed=overnight_closed,
        band_sleep=band_sleep,
        recent_band_steps=recent_steps,
        confirmed_pc_idle=confirmed_pc_idle,
    )

    if decision["action"] == "cancel":
        cancelled = await covenant.cancel()
        if cancelled:
            logger.info("自动入睡缓冲期已撤销（%s）: session=%s", decision["reason"], session_id[:20])
    elif decision["action"] == "activate":
        buffer_minutes = int(settings["buffer_minutes"])
        activated = await covenant.activate(
            session_id,
            countdown_seconds=buffer_minutes * 60,
            duration_minutes=buffer_minutes,
            reservation_kind="auto_sleep",
            source_reason=decision["reason"],
        )
        if activated:
            logger.info("已触发自动入睡日结缓冲（%s）: session=%s", decision["reason"], session_id[:20])
            if settings.get("notify_mobile", True):
                updated_state = covenant.snapshot_sync()
                await send_auto_sleep_mobile_notice(
                    session_id=session_id,
                    deadline_epoch=updated_state.get("deadline_epoch"),
                    buffer_minutes=buffer_minutes,
                    deferred_to_midnight=bool(updated_state.get("deferred_to_midnight")),
                    channel=decision["channel"],
                )
    return decision


def _has_unclosed_day_topic_sync(now: datetime) -> bool:
    from daily_close import overnight_already_closed
    from topic_end_maintenance import resolve_topic_date

    today = now.strftime("%Y-%m-%d")
    yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
    for row in _list_active_topic_rows():
        sid = str(row.get("session_id") or "")
        start_time = str(row.get("start_time") or "")
        if not sid or not start_time:
            continue
        topic_date = resolve_topic_date(start_time, now)
        if topic_date == today or (topic_date == yesterday and now.hour < 6):
            if not overnight_already_closed(sid, now):
                return True
    return False


def sleep_guard_status(now: Optional[datetime] = None) -> Optional[tuple[str, bool]]:
    """Return ``(defer_reason, exempt_max_defer)`` if power sleep should wait for day-end."""
    current = _to_local_naive(now or datetime.now())
    try:
        from conversation_covenant import get_conversation_covenant_service
        cov = get_conversation_covenant_service().snapshot_sync()
        if cov.get("active"):
            return ("waiting_covenant_day_end", True)
    except Exception:
        pass

    settings = get_auto_sleep_settings()
    if not settings.get("enabled"):
        return None
    if not is_within_window(current, settings["start_time"], settings["end_time"]):
        return None
    try:
        if _has_unclosed_day_topic_sync(current):
            return ("waiting_auto_sleep_day_end", True)
    except Exception:
        return None
    return None


def day_end_planning_fact(now: Optional[datetime] = None) -> str:
    """Return an objective short fact block for Wander POWER_SCHEDULE planning."""
    current = _to_local_naive(now or datetime.now())
    settings = get_auto_sleep_settings()
    parts: list[str] = []

    try:
        from conversation_covenant import get_conversation_covenant_service
        cov = get_conversation_covenant_service().snapshot_sync()
    except Exception:
        cov = {}

    if cov.get("active"):
        deadline_epoch = cov.get("deadline_epoch")
        deadline_text = (
            datetime.fromtimestamp(float(deadline_epoch)).strftime("%H:%M")
            if deadline_epoch
            else "次日 00:00"
        )
        kind_label = {
            "auto_sleep": "自动识别入睡预约",
            "manual": "深夜手动结束预约",
        }.get(str(cov.get("reservation_kind") or ""), "晚安约定倒计时")
        parts.append(f"今日话题结束预约进行中（{kind_label}，预计 {deadline_text} 触发日结）。")
    else:
        has_unclosed = False
        try:
            has_unclosed = _has_unclosed_day_topic_sync(current)
        except Exception:
            has_unclosed = False
        if has_unclosed:
            parts.append("今日仍有活跃话题尚未日结。")
        else:
            parts.append("今日暂无未结活跃话题。")

    if settings.get("enabled"):
        parts.append(
            f"夜间自动入睡识别已开启（时段 {settings['start_time']}~{settings['end_time']}，"
            f"无手环兜底 {settings['fallback_quiet_minutes']} 分钟）；在识别窗内尚未闭日前，系统会自动暂缓电脑休眠以等待闭日完成。"
        )
    else:
        parts.append("夜间自动入睡识别当前未开启。")

    eval_info = get_auto_sleep_monitor().last_evaluation
    quiet_min = eval_info.get("quiet_minutes")
    if isinstance(quiet_min, (int, float)) and quiet_min > 0:
        parts.append(f"当前已观测到连续设备静默约 {int(quiet_min)} 分钟。")

    return "\n".join(parts)
