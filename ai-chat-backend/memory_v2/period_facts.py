"""Read-only deterministic period aggregates across Sentinel, Wander, and Habit Radar.

These counts and averages ground period summaries and the Profile timeline without
inventing coverage for missing days, sparse sensor samples, or unexecuted activities.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any, Mapping


_BACKEND_ROOT = Path(__file__).resolve().parents[1]
_UNEXECUTED_PREFIX = "本次尚未执行就结束"

WANDER_CLUSTERS: dict[str, tuple[str, ...]] = {
    "music": ("listen_music",),
    "gaming": ("play_game",),
    "reading": ("browse_bookmarks",),
    "creation": (
        "visit_workshop",
        "workshop_create",
        "workshop_continue",
        "workshop_history",
        "keyword_expansion",
    ),
    "social_world": (
        "browse_social_feed",
        "browse_news",
        "browse_xiaohongshu",
        "check_xiaohongshu_interactions",
        "xhs_direct_messages",
    ),
    "care_reflection": (
        "user_tracking",
        "self_reflection",
        "memory_fetch",
    ),
}

_ACTIVITY_TO_CLUSTER = {
    act_type: cluster
    for cluster, types in WANDER_CLUSTERS.items()
    for act_type in types
}


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    return connection


def _finite_nonneg(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    if not math.isfinite(val) or val < 0:
        return None
    return val


def _collect_sentinel(db_path: Path, date_from: str, date_to: str, window_days: int) -> dict[str, Any]:
    if not db_path.is_file():
        return {"available": False}
    try:
        from habit_radar.sentinel_facts import _read_evidence
    except Exception:
        _read_evidence = None

    try:
        with closing(_open_readonly(db_path)) as conn:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(daily_health_summary)")}
            if "date" not in cols:
                return {"available": False}
            wanted = [
                col for col in (
                    "date", "steps", "outing_steps", "sleep_min", "sleep_score",
                    "hr_avg", "pc_active_min", "screen_time_total_min", "field_evidence",
                )
                if col in cols
            ]
            rows = conn.execute(
                f"SELECT {', '.join(wanted)} FROM daily_health_summary "
                "WHERE date BETWEEN ? AND ? ORDER BY date",
                (date_from, date_to),
            ).fetchall()
    except (OSError, sqlite3.Error):
        return {"available": False}

    if not rows:
        return {"available": True, "window_days": window_days, "summary_days": 0}

    steps_vals: list[float] = []
    outing_days = 0
    sleep_mins: list[float] = []
    sleep_scores: list[float] = []
    hr_vals: list[float] = []
    pc_mins: list[int] = []
    phone_mins: list[int] = []

    for row in rows:
        day_key = str(row["date"])
        steps = _finite_nonneg(row["steps"]) if "steps" in cols else None
        if steps is not None:
            steps_vals.append(steps)
        outing = _finite_nonneg(row["outing_steps"]) if "outing_steps" in cols else None
        if outing is not None and outing > 0:
            outing_days += 1
        sleep_m = _finite_nonneg(row["sleep_min"]) if "sleep_min" in cols else None
        if sleep_m is not None and sleep_m > 0:
            sleep_mins.append(sleep_m)
        s_score = _finite_nonneg(row["sleep_score"]) if "sleep_score" in cols else None
        if s_score is not None and s_score > 0:
            sleep_scores.append(s_score)
        hr = _finite_nonneg(row["hr_avg"]) if "hr_avg" in cols else None
        if hr is not None and hr > 0:
            hr_vals.append(hr)

        if _read_evidence is not None and "field_evidence" in cols:
            raw_pc = _finite_nonneg(row["pc_active_min"]) if "pc_active_min" in cols else None
            raw_phone = (
                _finite_nonneg(row["screen_time_total_min"])
                if "screen_time_total_min" in cols
                else None
            )
            values_for_contract = {
                "pc_active_min": int(raw_pc) if raw_pc is not None else None,
                "screen_time_total_min": int(raw_phone) if raw_phone is not None else None,
            }
            accepted = _read_evidence(row["field_evidence"], values_for_contract, day_key)
            pc_contract = accepted.get("pc_active_min")
            if (
                pc_contract
                and pc_contract.get("day_closed")
                and pc_contract.get("coverage_fraction", 0) >= 0.75
                and values_for_contract["pc_active_min"] is not None
            ):
                pc_mins.append(int(values_for_contract["pc_active_min"]))
            phone_contract = accepted.get("screen_time_total_min")
            if (
                phone_contract
                and phone_contract.get("day_closed")
                and values_for_contract["screen_time_total_min"] is not None
            ):
                phone_mins.append(int(values_for_contract["screen_time_total_min"]))

    result: dict[str, Any] = {
        "available": True,
        "window_days": window_days,
        "summary_days": len(rows),
    }
    if steps_vals:
        result["steps"] = {
            "observed_days": len(steps_vals),
            "avg": int(round(sum(steps_vals) / len(steps_vals))),
            "min": int(round(min(steps_vals))),
            "max": int(round(max(steps_vals))),
            "outing_days": outing_days,
        }
    if sleep_mins:
        result["sleep"] = {
            "observed_days": len(sleep_mins),
            "avg_hours": round(sum(sleep_mins) / len(sleep_mins) / 60.0, 1),
            **({"avg_score": int(round(sum(sleep_scores) / len(sleep_scores)))} if sleep_scores else {}),
        }
    if hr_vals:
        result["heart_rate"] = {
            "observed_days": len(hr_vals),
            "avg": round(sum(hr_vals) / len(hr_vals), 1),
        }
    if pc_mins:
        result["pc_active_min"] = {
            "observed_days": len(pc_mins),
            "avg_min": int(round(sum(pc_mins) / len(pc_mins))),
            "caveat": "仅统计已闭合且采样覆盖率≥75%的自然日，用途未知",
        }
    if phone_mins:
        result["screen_time_total_min"] = {
            "observed_days": len(phone_mins),
            "avg_min": int(round(sum(phone_mins) / len(phone_mins))),
            "caveat": "采集覆盖率未知，仅作已记录区间下界",
        }
    return result


def _collect_wander(db_path: Path, date_from: str, date_to: str) -> dict[str, Any]:
    if not db_path.is_file():
        return {"available": False}
    try:
        with closing(_open_readonly(db_path)) as conn:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='wander_activities'"
            ).fetchone()
            if not has_table:
                return {"available": False}
            rows = conn.execute(
                "SELECT activity_type, state, summary, substr(created_at, 1, 10) AS day_key "
                "FROM wander_activities "
                "WHERE state IN ('completed', 'interrupted', 'aborted') "
                "AND substr(created_at, 1, 10) BETWEEN ? AND ? "
                "ORDER BY created_at",
                (date_from, date_to),
            ).fetchall()
    except (OSError, sqlite3.Error):
        return {"available": False}

    type_counts: Counter[str] = Counter()
    cluster_counts: Counter[str] = Counter()
    active_days: set[str] = set()
    highlights: list[dict[str, str]] = []
    priority_clusters = ("creation", "reading", "gaming", "music", "social_world")

    for row in rows:
        act_type = str(row["activity_type"] or "").strip()
        summary = str(row["summary"] or "").strip()
        if not act_type or not summary or summary.startswith(_UNEXECUTED_PREFIX):
            continue
        type_counts[act_type] += 1
        cluster = _ACTIVITY_TO_CLUSTER.get(act_type, "other")
        cluster_counts[cluster] += 1
        active_days.add(str(row["day_key"]))
        if cluster in priority_clusters and len(highlights) < 24:
            highlights.append({
                "date": str(row["day_key"]),
                "cluster": cluster,
                "activity_type": act_type,
                "summary": summary,
            })

    if not type_counts:
        return {"available": True, "total_activities": 0, "active_days": 0}

    return {
        "available": True,
        "total_activities": sum(type_counts.values()),
        "active_days": len(active_days),
        "by_cluster": {
            cluster: int(cluster_counts[cluster])
            for cluster in (*WANDER_CLUSTERS.keys(), "other")
            if cluster_counts[cluster] > 0
        },
        "top_activities": [
            {"activity_type": act_type, "count": count}
            for act_type, count in type_counts.most_common(6)
        ],
        "highlights": highlights[:8],
    }


def _collect_habit_radar(db_path: Path, date_from: str, date_to: str) -> dict[str, Any]:
    if not db_path.is_file():
        return {"available": False}
    try:
        with closing(_open_readonly(db_path)) as conn:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='radar_days'"
            ).fetchone()
            if not has_table:
                return {"available": False}
            rows = conn.execute(
                "SELECT active_date, report FROM radar_days "
                "WHERE status='complete' AND active_date BETWEEN ? AND ? "
                "ORDER BY active_date",
                (date_from, date_to),
            ).fetchall()
    except (OSError, sqlite3.Error):
        return {"available": False}

    if not rows:
        return {"available": True, "complete_days": 0, "dimensions": {}}

    dim_totals: Counter[str] = Counter()
    for row in rows:
        try:
            report = json.loads(row["report"] or "{}")
        except (ValueError, TypeError):
            continue
        dims = report.get("dimensions")
        if isinstance(dims, Mapping):
            for key, count in dims.items():
                if isinstance(count, int) and not isinstance(count, bool) and count > 0:
                    dim_totals[str(key)] += count

    return {
        "available": True,
        "complete_days": len(rows),
        "dimensions": dict(dim_totals),
    }


def collect_period_facts(
    date_from: str,
    date_to: str,
    *,
    sentinel_db_path: Path | None = None,
    wander_db_path: Path | None = None,
    habit_radar_db_path: Path | None = None,
) -> dict[str, Any]:
    """Collect deterministic read-only stats for [date_from, date_to]."""

    start = date.fromisoformat(date_from)
    end = date.fromisoformat(date_to)
    if start > end:
        raise ValueError("date_from must not be after date_to")
    window_days = (end - start).days + 1

    sentinel_path = sentinel_db_path or (_BACKEND_ROOT / "silicon_perception" / "data" / "silicon_perception.db")
    wander_path = wander_db_path or (_BACKEND_ROOT / "events" / "wander_runtime.db")
    radar_path = habit_radar_db_path or (_BACKEND_ROOT / "events" / "habit_radar_shadow.db")

    return {
        "date_from": date_from,
        "date_to": date_to,
        "window_days": window_days,
        "sentinel": _collect_sentinel(sentinel_path, date_from, date_to, window_days),
        "wander": _collect_wander(wander_path, date_from, date_to),
        "habit_radar": _collect_habit_radar(radar_path, date_from, date_to),
    }


def render_facts_for_prompt(facts: Mapping[str, Any] | None) -> str:
    """Format verified stats concisely for grounding period encoder prompts."""

    if not facts:
        return ""
    lines: list[str] = []
    sentinel = facts.get("sentinel") or {}
    if sentinel.get("available") and sentinel.get("summary_days", 0) > 0:
        parts = [f"有效记录{sentinel['summary_days']}/{sentinel.get('window_days', '?')}天"]
        sleep = sentinel.get("sleep")
        if sleep:
            score_note = f"（睡眠评分均{sleep['avg_score']}）" if "avg_score" in sleep else ""
            parts.append(f"睡眠{sleep['observed_days']}天日均{sleep['avg_hours']}小时{score_note}")
        steps = sentinel.get("steps")
        if steps:
            parts.append(
                f"步数{steps['observed_days']}天日均{steps['avg']}（外出记录{steps['outing_days']}天）"
            )
        pc = sentinel.get("pc_active_min")
        if pc:
            parts.append(f"高覆盖电脑活跃{pc['observed_days']}天日均{pc['avg_min']}分钟")
        phone = sentinel.get("screen_time_total_min")
        if phone:
            parts.append(f"手机已记录使用区间{phone['observed_days']}天日均{phone['avg_min']}分钟（采集覆盖未知）")
        lines.append("人类伙伴设备客观统计：" + "；".join(parts) + "。")

    radar = facts.get("habit_radar") or {}
    if radar.get("available") and radar.get("complete_days", 0) > 0 and radar.get("dimensions"):
        dim_labels = {
            "sleep_rhythm": "作息",
            "food": "饮食",
            "work": "工作学习",
            "leisure": "休闲",
            "expression": "表达沟通",
        }
        dim_text = "、".join(
            f"{dim_labels.get(k, k)}{v}条"
            for k, v in sorted(radar["dimensions"].items(), key=lambda kv: -kv[1])
        )
        lines.append(f"人类伙伴日常表达线索（{radar['complete_days']}天完成）：{dim_text}。")

    wander = facts.get("wander") or {}
    if wander.get("available") and wander.get("total_activities", 0) > 0:
        cluster_labels = {
            "music": "听歌",
            "gaming": "游戏",
            "reading": "阅读书柜",
            "creation": "创作工坊",
            "social_world": "社交见闻",
            "care_reflection": "守护与自省",
        }
        clusters = wander.get("by_cluster") or {}
        cluster_text = "、".join(
            f"{cluster_labels.get(k, k)}{v}次"
            for k, v in sorted(clusters.items(), key=lambda kv: -kv[1])
        )
        lines.append(
            f"K自主漫想统计（活跃{wander['active_days']}天，共{wander['total_activities']}次）：{cluster_text}。"
        )
    return "\n".join(lines)


__all__ = ["WANDER_CLUSTERS", "collect_period_facts", "render_facts_for_prompt"]
