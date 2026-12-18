"""健康追踪 (Health Tracker) API 路由 — 从 main.py 提取"""

from datetime import datetime
from fastapi import APIRouter

router = APIRouter(prefix="/api/health", tags=["health"])
from miband.router import router as miband_router
router.include_router(miband_router)


@router.get("")
async def health_overview():
    """用户健康数据聚合端点 — 融合哨兵状态 + 健康指标新鲜度。
    与 /monitor（debug 全量系统面板）定位不同：本端点面向用户，返回三大健康指标摘要。
    """
    import logging
    _log = logging.getLogger(__name__)

    # ── 哨兵状态 ──
    sentinel_info = {"running": False, "enabled": False, "tick_interval": 0}
    hr_info = {"connected": False, "last_reading": None, "last_time": None, "enabled": False, "error": None}
    try:
        from silicon_perception.sentinel import SENTINEL_AVAILABLE as _SA, get_sentinel
        if _SA:
            s = get_sentinel()
            if s is not None:
                st = s.status
                sentinel_info = {
                    "running": st.get("running", False),
                    "enabled": st.get("enabled", False),
                    "tick_interval": st.get("tick_interval", 0),
                }
                hr_info = {
                    "connected": st.get("hr_connection") == "connected",
                    "last_reading": st.get("hr_last_reading"),
                    "last_time": st.get("hr_last_reading_time"),
                    "enabled": st.get("hr_enabled", False),
                    "error": st.get("hr_error"),
                }
    except Exception as e:
        _log.warning(f"[health_overview] 哨兵状态获取失败: {e}")

    # ── 健康数据新鲜度 ──
    def _cache_summary(key: str) -> dict:
        try:
            from health_tracker.tracker import get_cache_or_stale
            data = get_cache_or_stale(key)
            raw = data.get("value")
            available = raw is not None
            result = {"available": available, "freshness": data.get("freshness", "未知"), "expired": data.get("expired", False)}
            if key == "steps" and available:
                # raw 可能是 dict（capture.py 格式）或 int（get_steps 直接写）
                if isinstance(raw, dict):
                    result["daily"] = raw.get("steps", raw.get("value", 0))
                else:
                    result["daily"] = raw
                # 外出差值
                from health_tracker.tracker import _cache
                od = _cache.get("outing_steps_diff", {})
                result["outing_diff"] = od.get("value", 0) if od else 0
            return result
        except Exception as e:
            _log.warning(f"[health_overview] 缓存读取失败 key={key}: {e}")
            return {"available": False, "error": str(e)}

    steps_info = _cache_summary("steps")
    sleep_info = _cache_summary("sleep")

    # ── 手机中继状态 ──
    phone_relay = False
    try:
        from shared_state import get_mobile_relay_callback
        _relay = get_mobile_relay_callback()
        phone_relay = _relay is not None
    except Exception:
        pass

    # ── 综合状态判定 ──
    degraded = []
    if not hr_info["connected"] and hr_info["enabled"]:
        degraded.append("心率未连接")
    if steps_info["expired"]:
        degraded.append("步数数据过期")
    overall = "degraded" if degraded else "healthy"

    return {
        "status": overall,
        "degraded_reasons": degraded or None,
        "sentinel": sentinel_info,
        "heart_rate": hr_info,
        "steps": steps_info,
        "sleep": sleep_info,
        "phone_relay": phone_relay,
    }


@router.get("/status-log")
async def get_health_status_log(date: str = ""):
    """获取指定日期的状态切换日志。"""
    from health_tracker.status_log import get_status_log
    log = get_status_log()
    active_date = date if date else datetime.now().strftime("%Y-%m-%d")
    entries = log.get_log(active_date)
    return {"date": active_date, "entries": entries, "count": len(entries)}


@router.get("/current-status")
async def get_health_current_status():
    """获取最近一次状态切换。"""
    from health_tracker.status_log import get_status_log
    log = get_status_log()
    current = log.get_current_status()
    return {"current": current}


@router.get("/cache/{key}")
async def get_health_cache(key: str):
    """查询健康数据缓存（steps/sleep/spo2/heart_rate）。"""
    from health_tracker.tracker import get_cache_or_stale, _cache
    data = get_cache_or_stale(key)
    raw = data["value"]
    # 适配 capture.py 返回的 dict 格式 {value, time, captured_at} vs 旧格式 number/string
    if isinstance(raw, dict):
        if key == "spo2" and "spo2" in raw:
            raw = raw["spo2"]
        elif key == "sleep" and "sleep" in raw:
            raw = raw["sleep"]
        elif key == "steps" and "steps" in raw:
            raw = raw["steps"]
        elif "data" in raw:
            raw = raw["data"]
        elif "value" in raw:
            raw = raw["value"]
    result = {"key": key, "data": raw, "freshness": data["freshness"], "expired": data["expired"]}
    # 步数附加外出差值
    if key == "steps":
        od = _cache.get("outing_steps_diff", {})
        result["outing_diff"] = od.get("value", 0) if od else 0
    return result


@router.post("/capture/steps")
async def trigger_step_capture():
    from health_tracker.tracker import get_health_tracker
    return await get_health_tracker().capture_steps()


@router.get("/sync/pending")
async def get_pending_syncs():
    """获取未完成的同步记录。"""
    from health_tracker.sync_manager import get_sync_manager
    pending = [row for row in get_sync_manager().get_pending() if row["sync_type"] == "steps"]
    return {"pending": pending, "count": len(pending)}


@router.post("/sync/retry")
async def retry_health_sync(data_type: str = ""):
    """重试失败的同步。"""
    if not data_type:
        from health_tracker.sync_manager import get_sync_manager
        pending = get_sync_manager().get_pending_types()
        data_type = "steps" if "steps" in pending else ""
    if not data_type:
        return {"success": False, "error": "没有待重试的同步"}

    if data_type != "steps":
        return {"success": False, "error": "仅支持重试步数采集"}

    from health_tracker.tracker import get_health_tracker
    result = await get_health_tracker().capture_steps()
    return {"success": result.get("success", False), "data_type": data_type, "result": result}


# ── 每日健康汇总 ──────────────────────────────────────


@router.get("/daily")
async def get_daily_health(from_date: str = "", to_date: str = ""):
    """查询日期范围内的每日健康汇总。"""
    from silicon_perception.health_store import get_store
    from datetime import date as _date, timedelta as _td
    if not to_date:
        to_date = _date.today().isoformat()
    if not from_date:
        from_date = (_date.today() - _td(days=30)).isoformat()
    rows = get_store().get_daily_summaries(from_date, to_date)
    return {"from": from_date, "to": to_date, "count": len(rows), "data": rows}


@router.post("/steps/push")
async def push_steps(body: dict):
    """手机端推送步数。Body: {steps: int, source: str}。替代 relay 拉模式。"""
    from health_tracker.tracker import get_health_tracker, put_cache
    from silicon_perception.recording.health_store import get_store
    steps = body.get("steps", 0)
    today = datetime.now().strftime("%Y-%m-%d")
    ht = get_health_tracker()
    # 用手机推送的值直接写入（不再依赖 relay 拉取）
    ht._track_steps(steps)
    put_cache("steps", steps)
    get_store().upsert_daily_summary(today, steps=steps)
    return {"success": True, "steps": steps, "date": today}


@router.post("/gps/push")
async def push_gps(body: dict):
    """手机端推送 GPS。Body: {lat, lng, address?, category?}。替代 relay 拉模式。"""
    from silicon_perception.recording.health_store import get_store
    lat = body.get("lat")
    lng = body.get("lng")
    if lat is None or lng is None:
        return {"success": False, "error": "缺少 lat/lng"}
    get_store().insert_snapshot(
        location_lat=lat, location_lng=lng,
        location_address=body.get("address", ""),
        location_category=body.get("category", ""),
    )
    return {"success": True, "lat": lat, "lng": lng}


@router.get("/trends")
async def get_health_trends(days: int = 30):
    """健康趋势数据 + 行为基准摘要。供前端面板和监控台使用。"""
    from datetime import datetime, timedelta
    import sqlite3
    db_path = "silicon_perception/data/silicon_perception.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    rows = conn.execute(
        "SELECT * FROM daily_health_summary WHERE date >= ? ORDER BY date",
        (since,)
    ).fetchall()

    daily = []
    steps_vals, sleep_vals, hr_vals = [], [], []
    for r in rows:
        daily.append({
            "date": r["date"], "steps": r["steps"], "sleep_min": r["sleep_min"],
            "hr_min": r["hr_min"], "hr_max": r["hr_max"], "hr_avg": r["hr_avg"],
            "outing_steps": r["outing_steps"], "avg_steps_7d": r["avg_steps_7d"],
        })
        if r["steps"]: steps_vals.append(r["steps"])
        if r["sleep_min"]: sleep_vals.append(r["sleep_min"])

    # 心率7天趋势
    hr_rows = conn.execute(
        "SELECT AVG(heart_rate) as avg_hr, date(timestamp) as d FROM health_snapshots "
        "WHERE heart_rate IS NOT NULL AND timestamp >= ? GROUP BY d ORDER BY d",
        ((datetime.now() - timedelta(days=7)).isoformat(),)
    ).fetchall()
    for r in hr_rows:
        if r["avg_hr"]:
            hr_vals.append({"date": r["d"], "avg_hr": round(r["avg_hr"])})

    conn.close()

    # 行为基准
    baseline = {}
    try:
        from silicon_perception.analysis.behavior_profile import get_behavior_profile
        bp = get_behavior_profile()
        baseline = bp.get_debug_view()
    except Exception:
        pass

    return {
        "daily": daily,
        "hr_trend_7d": hr_vals,
        "summary": {
            "steps_avg_30d": round(sum(steps_vals) / len(steps_vals)) if steps_vals else 0,
            "sleep_avg_30d": round(sum(sleep_vals) / len(sleep_vals)) if sleep_vals else 0,
            "days_with_data": len(daily),
        },
        "behavior_baseline": baseline,
    }


# ── 行为基准 API（Phase 4）──────────────────────────


@router.get("/baseline")
async def get_behavior_baseline():
    """获取全量行为基线：置信度 + 7维度 stats + 趋势方向 + 漂移状态。"""
    try:
        from silicon_perception.analysis.behavior_profile import get_behavior_profile
        bp = get_behavior_profile()
        debug = bp.get_debug_view()

        # 趋势信号
        trends = {}
        try:
            from silicon_perception.analysis.trend_calculator import get_trend_signals
            trends = get_trend_signals()
        except Exception:
            pass

        # 漂移状态
        drift = bp._cache.get("_drift", {})

        return {
            "confidence": debug.get("confidence", 0),
            "cold_start": debug.get("confidence", 0) < 0.7,
            "dimensions": debug.get("dimensions", {}),
            "trend_signals": trends,
            "drift": drift,
        }
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"基线查询失败: {e}")
        return {"confidence": 0, "cold_start": True, "dimensions": {}, "trend_signals": {}, "drift": {}}


@router.get("/baseline/trends")
async def get_behavior_trends():
    """获取趋势数据：每维度 slope/R²/方向/强度。"""
    try:
        from silicon_perception.analysis.trend_calculator import _trend_cache
        return {"trends": _trend_cache}
    except Exception:
        return {"trends": {}}


@router.get("/baseline/deviations")
async def get_baseline_deviations(days: int = 7):
    """获取偏离时间线：时间/维度/z_score/严重度/复合信号。"""
    import sqlite3
    from datetime import datetime, timedelta

    try:
        db_path = "silicon_perception/data/silicon_perception.db"
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
        rows = conn.execute(
            "SELECT * FROM baseline_deviations WHERE created_at >= ? ORDER BY timestamp DESC LIMIT 200",
            (since,)
        ).fetchall()
        conn.close()

        deviations = []
        for r in rows:
            deviations.append({
                "timestamp": r["timestamp"],
                "dimension": r["dimension"],
                "current_value": r["current_value"],
                "baseline_mean": r["baseline_mean"],
                "z_score": r["z_score"],
                "severity": r["severity"],
                "deviation_direction": r["deviation_direction"],
                "compound_group_id": r["compound_group_id"],
                "first_seen_at": r["first_seen_at"],
                "repeat_count": r["repeat_count"],
                "last_seen_at": r["last_seen_at"],
            })

        # 按 compound_group_id 分组的复合信号摘要
        from collections import defaultdict
        groups = defaultdict(list)
        for d in deviations:
            gid = d.get("compound_group_id")
            if gid:
                groups[gid].append(d["dimension"])

        return {
            "days": days,
            "count": len(deviations),
            "deviations": deviations,
            "compound_groups": {gid: dims for gid, dims in groups.items() if len(dims) >= 2},
        }
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"偏离查询失败: {e}")
        return {"days": days, "count": 0, "deviations": [], "compound_groups": {}}


@router.get("/baseline/drift")
async def get_baseline_drift():
    """获取基线漂移状态。"""
    try:
        from silicon_perception.analysis.behavior_profile import get_behavior_profile
        bp = get_behavior_profile()
        return {"drift": bp._cache.get("_drift", {})}
    except Exception:
        return {"drift": {}}
