# 健康记录查询：手机同步的手环原始记录 + 哨兵 HealthStore。
# 本工具读取已采集的数据与统计，不发起新的蓝牙测量。
import logging
import re
from datetime import datetime, timedelta

from .base_tool import BaseTool, ToolResult, ToolStatus
from miband.receipts import duration_text, heart_stats_receipt, recorded_time

logger = logging.getLogger(__name__)




# ─── 哨兵查询（通过 HealthStore 单例）─────────────────


def _read_latest_hr_from_sentinel() -> tuple | None:
    """从哨兵 SQLite 读最近一次心率: (hr_value, timestamp_iso) 或 None。
    回看窗口 10min——超窗视为无最新数据（手环没戴/断连不吐数据），
    防把几小时前旧值当"最新"报出。"""
    try:
        from silicon_perception.recording.health_store import get_store
        snaps = get_store().get_recent_snapshots(lookback_seconds=600)
        for row in snaps:
            if row.get("heart_rate") is not None:
                return (int(row["heart_rate"]), row["timestamp"])
        return None
    except Exception as e:
        logger.warning(f"哨兵心率读取失败: {e}")
        return None


def _read_hr_stats_from_sentinel(seconds: int = 15) -> dict | None:
    """从哨兵 SQLite 读最近 N 秒心率统计: {avg, min, max, count, latest, time}"""
    try:
        from silicon_perception.recording.health_store import get_store
        stats = get_store().get_heart_rate_stats(seconds)
        if stats and stats.get("count", 0) > 0:
            return stats
        return None
    except Exception as e:
        logger.warning(f"哨兵心率统计失败: {e}")
        return None




class BandTool(BaseTool):
    name = "band"
    single_use = False
    single_use_success_only = True
    max_calls_per_round = 4
    description = (
        "查询哨兵已持续监测的健康数据。操作：heart_rate（心率）| heart_rate_continuous（连续心率）| "
        "steps（步数）| sleep（睡眠）| spo2（血氧）| all_health（全部）| daily（今日健康概览）"
    )
    flash_description = "查已采集的健康记录——心率/步数/睡眠/血氧与时段统计"
    _METRICS = {
        '步数': 'steps', '睡眠': 'sleep', '心率': 'heart_rate',
        '血氧': 'spo2', '今日概览': 'daily', '全部健康数据': 'all_health',
    }
    _QUALIFIER_RE = re.compile(
        r"\d|昨天|前天|昨晚|上周|最近|持续|连续|回看|秒|分钟|小时|历史|基线|周对比"
    )
    _NOISE_WORDS_RE = re.compile(
        r"查一下|查看|查查|看看|看下|获取|测一下|今日|今天|当前|最新|现在|"
        r"人类伙伴的?|手环|数据|记录|情况|一下|呢|吧"
    )
    _SPLIT_RE = re.compile(r"(?:以及|还有|和|及|与|加|/|[\s，,、。！？!?:：·\-])+")
    _SINGLE_METRIC_ALIASES = {
        **_METRICS,
        "全部": "all_health",
        "全部健康": "all_health",
        "健康": "all_health",
        "概览": "daily",
        "健康概览": "daily",
    }
    _METRIC_TOKENS = {
        "心率": "heart_rate",
        "心跳": "heart_rate",
        "步数": "steps",
        "睡眠": "sleep",
        "血氧": "spo2",
        "今日概览": "daily",
        "概览": "daily",
        "全部健康数据": "all_health",
        "全部": "all_health",
    }
    pro_guide = ('想翻翻手环记下的身体近况，可以直接写' + '、'.join(_METRICS)
                 + '。想回看一段心率时，写上时长。')

    def compile_action_text(self, instruction):
        text = (instruction or "").strip()
        action = self._METRICS.get(text)
        if action:
            return {'action': action}
        if not text or self._QUALIFIER_RE.search(text):
            return None
        cleaned = self._NOISE_WORDS_RE.sub("", text).strip()
        if not cleaned:
            return None
        single = self._SINGLE_METRIC_ALIASES.get(cleaned)
        if single:
            return {'action': single}
        parts = [part for part in self._SPLIT_RE.split(cleaned) if part]
        if len(parts) >= 2 and all(part in self._METRIC_TOKENS for part in parts):
            actions = [self._METRIC_TOKENS[part] for part in parts]
            if len(set(actions)) == 1:
                return {'action': actions[0]}
            return {'action': 'daily' if 'daily' in actions else 'all_health'}
        return None

    parameters_schema = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "heart_rate", "heart_rate_continuous",
                    "steps", "sleep", "spo2", "stress", "pai", "respiratory_rate", "all_health", "daily",
                    # Flash 模糊匹配别名
                    "heart", "heartrate", "heartbeat", "pulse",
                    "步数", "睡眠", "血氧", "全部", "每日", "今天怎么样",
                ],
                "description": (
                    "操作类型。heart_rate=最近心率记录, heart_rate_continuous=回看已采集心率, "
                    "steps=今日步数, sleep=昨晚睡眠, spo2=血氧, "
                    "all_health=全部, daily=今日健康概览（含周对比和基线）"
                ),
            },
            "duration": {
                "type": "integer",
                "description": "心率记录回看时长（秒，5至300），仅 heart_rate_continuous 需要，默认 15",
                "default": 15,
            },
        },
        "required": ["action"],
    }

    _ACTION_MAP = {
        "heart": "heart_rate", "heartrate": "heart_rate",
        "heartbeat": "heart_rate", "pulse": "heart_rate",
        **_METRICS,
        "全部": "all_health", "每日": "daily", "今天怎么样": "daily",
    }

    def __init__(self):
        pass  # 不再需要 _adb_forwarded 状态

    def get_user_facing_description(self, **kwargs) -> str:
        action = kwargs.get("action", "")
        action = self._ACTION_MAP.get(action, action)
        if action == "heart_rate":
            return "正在查询人类伙伴的心率..."
        elif action == "heart_rate_continuous":
            dur = max(5, min(300, int(kwargs.get("duration", 15))))
            return f"正在查询人类伙伴最近 {duration_text(dur)}的心率..."
        elif action == "steps":
            return "正在查询人类伙伴的今日步数..."
        elif action == "sleep":
            return "正在查询人类伙伴的睡眠数据..."
        elif action == "spo2":
            return "正在查询人类伙伴的血氧数据..."
        elif action == "all_health":
            return "正在查询人类伙伴的全部健康数据..."
        elif action == "daily":
            return "正在查询人类伙伴的今日健康概览..."
        return "正在查询人类伙伴的健康数据..."

    async def execute(self, **kwargs) -> ToolResult:
        action = kwargs.get("action", "heart_rate")
        action = self._ACTION_MAP.get(action, action)
        from miband.context import query as band_query
        if action == 'heart_rate_continuous':
            from miband.store import heart_stats
            duration = max(5, min(300, int(kwargs.get('duration', 15))))
            stats = heart_stats(duration)
            if stats:
                return ToolResult(status=ToolStatus.SUCCESS, content=heart_stats_receipt(
                    stats, stats['window_seconds'], '小米手环7（手机蓝牙同步）'))
        if action in ('stress', 'pai', 'respiratory_rate'):
            return ToolResult(status=ToolStatus.ERROR, content='该手环指标的数据源尚未接通，目前没有真实测量数据。')
        # Explicit source/time; existing phone/health-store path remains when absent.
        if action in ('heart_rate', 'steps', 'sleep'):
            observation = band_query(action)
            if observation:
                return ToolResult(status=ToolStatus.SUCCESS, content=observation)

        # ── 心率操作：回退读哨兵 SQLite ──
        if action == "heart_rate":
            result = _read_latest_hr_from_sentinel()
            if result:
                hr, ts = result
                freshness = f"测于 {recorded_time(ts)}（北京时间）"
                stats = _read_hr_stats_from_sentinel(seconds=30)
                extra = ""
                if stats and stats["count"] > 1:
                    extra = (
                        f" | 最近 30 秒: 最低 {stats['min']}, 最高 {stats['max']}, "
                        f"平均 {stats['avg']} ({stats['count']} 次)"
                    )
                return ToolResult(
                    status=ToolStatus.SUCCESS,
                    content=f"人类伙伴的心率: {hr} bpm（{freshness}）{extra}",
                )
            return ToolResult(
                status=ToolStatus.ERROR,
                content="哨兵最近 10 分钟未取得心率记录。",
                error="哨兵心率缓存为空",
            )

        if action == "heart_rate_continuous":
            duration = int(kwargs.get("duration", 15))
            duration = max(5, min(300, duration))
            stats = _read_hr_stats_from_sentinel(seconds=duration)
            if stats:
                return ToolResult(
                    status=ToolStatus.SUCCESS,
                    content=heart_stats_receipt(stats, duration, '哨兵健康记录'),
                )
            return ToolResult(
                status=ToolStatus.ERROR,
                content=f"哨兵最近 {duration_text(duration)}无心率记录。",
                error="哨兵无连续心率数据",
            )

        # ── 步数/睡眠/血氧/每日：从哨兵 HealthStore 读取 ──
        if action == "steps":
            return await self._get_steps_from_store()
        elif action == "sleep":
            return await self._get_sleep_from_store()
        elif action == "spo2":
            return await self._get_spo2_from_store()
        elif action == "all_health":
            return await self._get_all_health_from_store()
        elif action == "daily":
            return await self._get_daily_overview()

        return ToolResult(
            status=ToolStatus.ERROR, content="", error=f"未知操作: {action}"
        )

    # ─── 哨兵 HealthStore 数据读取方法 ───────────────────

    async def _get_steps_from_store(self) -> ToolResult:
        """从哨兵 HealthStore 读取今日步数。"""
        try:
            from silicon_perception.recording.health_store import get_store
            store = get_store()
            # 优先：health_snapshots 最新一条（取最近值，不翻找旧的非零值）
            snaps = store.get_recent_snapshots(lookback_seconds=600)
            for row in snaps:
                steps = row.get("steps_today")
                if steps is not None:
                    ts = row.get("timestamp", "")
                    freshness = f"记录于 {recorded_time(ts)}（北京时间）"
                    return ToolResult(
                        status=ToolStatus.SUCCESS,
                        content=f"今日步数 {int(steps)} 步（{freshness}）",
                    )
            # 回退：daily_health_summary
            today = datetime.now().strftime("%Y-%m-%d")
            summaries = store.get_daily_summaries(today, today)
            if summaries:
                s = summaries[0]
                ds = s.get("steps")
                if ds is not None:
                    return ToolResult(status=ToolStatus.SUCCESS, content=f"今日步数 {int(ds)} 步（今日汇总）")
            return ToolResult(status=ToolStatus.ERROR, content="哨兵暂无今日步数数据。手机连接后会通过传感器自动采集。", error="无步数数据")
        except Exception as e:
            logger.warning(f"[BandTool] 步数读取失败: {e}")
            return ToolResult(status=ToolStatus.ERROR, content="步数数据读取失败。", error=str(e))

    async def _get_sleep_from_store(self) -> ToolResult:
        """从哨兵 daily_health_summary 读取昨日睡眠数据。"""
        try:
            from silicon_perception.recording.health_store import get_store
            store = get_store()
            yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
            summaries = store.get_daily_summaries(yesterday, yesterday)
            if summaries and summaries[0].get("sleep_min") is not None:
                sleep_min = int(summaries[0]["sleep_min"])
                hours = sleep_min // 60
                minutes = sleep_min % 60
                return ToolResult(
                    status=ToolStatus.SUCCESS,
                    content=f"昨晚睡眠约 {hours} 小时 {minutes} 分钟",
                )
            return ToolResult(status=ToolStatus.ERROR, content="哨兵暂无昨晚睡眠数据。睡眠数据需通过手机上传。", error="无睡眠数据")
        except Exception as e:
            logger.warning(f"[BandTool] 睡眠读取失败: {e}")
            return ToolResult(status=ToolStatus.ERROR, content="睡眠数据读取失败。", error=str(e))

    async def _get_spo2_from_store(self) -> ToolResult:
        """从哨兵 daily_health_summary 读取血氧数据。"""
        try:
            from silicon_perception.recording.health_store import get_store
            store = get_store()
            today = datetime.now().strftime("%Y-%m-%d")
            summaries = store.get_daily_summaries(today, today)
            if summaries:
                s = summaries[0]
                spo2_min = s.get("spo2_min")
                spo2_max = s.get("spo2_max")
                if spo2_min is not None and spo2_max is not None:
                    return ToolResult(
                        status=ToolStatus.SUCCESS,
                        content=f"今日血氧: {spo2_min}% ~ {spo2_max}%",
                    )
            return ToolResult(status=ToolStatus.ERROR, content="哨兵暂无血氧数据。请通过手机上传健康报告。", error="无血氧数据")
        except Exception as e:
            logger.warning(f"[BandTool] 血氧读取失败: {e}")
            return ToolResult(status=ToolStatus.ERROR, content="血氧数据读取失败。", error=str(e))

    async def _get_all_health_from_store(self) -> ToolResult:
        """汇总所有健康数据（全部从 HealthStore）。"""
        steps_r = await self._get_steps_from_store()
        sleep_r = await self._get_sleep_from_store()
        spo2_r = await self._get_spo2_from_store()

        hr_result = _read_latest_hr_from_sentinel()
        hr_line = ""
        if hr_result:
            hr, ts = hr_result
            hr_line = f"❤️ 哨兵心率: {hr} bpm（测于 {recorded_time(ts)}，北京时间）"
        else:
            hr_line = "❤️ 心率: 暂无数据"

        lines = ["健康数据汇总:", hr_line]
        from miband.context import facts as band_facts
        band_observation = band_facts()
        if band_observation:
            lines.append(band_observation)
        if steps_r.status == ToolStatus.SUCCESS:
            lines.append(f"🚶 {steps_r.content}")
        if sleep_r.status == ToolStatus.SUCCESS:
            lines.append(f"😴 {sleep_r.content}")
        if spo2_r.status == ToolStatus.SUCCESS:
            lines.append(f"🩸 {spo2_r.content}")

        return ToolResult(status=ToolStatus.SUCCESS, content="\n".join(lines))

    async def _get_daily_overview(self) -> ToolResult:
        """今日健康概览：每日汇总 + 周对比 + 7天行为基线。"""
        try:
            from silicon_perception.recording.health_store import get_store
            store = get_store()
            today = datetime.now().strftime("%Y-%m-%d")
            parts = ["今日健康概览:"]

            # 1. 今日汇总
            summaries = store.get_daily_summaries(today, today)
            if summaries:
                s = summaries[0]
                if s.get("steps"):
                    parts.append(f"步数: {int(s['steps'])} 步")
                if s.get("hr_avg"):
                    parts.append(f"心率: {int(s['hr_min'])}~{int(s['hr_max'])} bpm（平均 {int(s['hr_avg'])}）")
                if s.get("sleep_min"):
                    h, m = int(s["sleep_min"]) // 60, int(s["sleep_min"]) % 60
                    parts.append(f"睡眠: {h} 小时 {m} 分钟")
                if s.get("pc_active_min"):
                    parts.append(f"PC活跃: {int(s['pc_active_min'])} 分钟")
                if s.get("screen_time_total_min") is not None:
                    parts.append(f"手机屏幕: {int(s['screen_time_total_min'])} 分钟")
                if s.get("reply_count"):
                    parts.append(f"今日回复: {int(s['reply_count'])} 条")
                if s.get("behavior_chain"):
                    parts.append(f"行为链: {s['behavior_chain']}")

            # 2. 周对比
            try:
                weekly = store.get_weekly_comparison()
                if weekly:
                    sd = weekly.get("steps_delta")
                    wp = weekly.get("sleep_delta")
                    trend_parts = []
                    if sd is not None and sd != 0:
                        direction = "↑" if sd > 0 else "↓"
                        trend_parts.append(f"步数{direction}{abs(sd):.0f}%")
                    if wp is not None and wp != 0:
                        direction = "↑" if wp > 0 else "↓"
                        trend_parts.append(f"睡眠{direction}{abs(wp):.0f}%")
                    if trend_parts:
                        parts.append(f"本周 vs 上周: {', '.join(trend_parts)}")
            except Exception:
                pass

            # 3. 7天行为基线
            try:
                from silicon_perception.analysis.behavior_profile import BehaviorProfile
                bp = BehaviorProfile(store)
                baseline_text = bp.get_context()
                if baseline_text:
                    parts.append(f"7天基线: {baseline_text}")
            except Exception:
                pass

            from miband.context import facts as band_facts
            band_observation = band_facts()
            if band_observation:
                parts.append(band_observation)
            if len(parts) == 1:
                parts.append("暂无今日汇总数据。")

            return ToolResult(status=ToolStatus.SUCCESS, content="\n".join(parts))
        except Exception as e:
            logger.warning(f"[BandTool] 每日概览失败: {e}")
            return ToolResult(status=ToolStatus.ERROR, content="健康概览数据读取失败。", error=str(e))
