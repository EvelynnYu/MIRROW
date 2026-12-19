"""Read-only API projection unifying multi-horizon periods, stats, and book links."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from . import books


_EDIT_LOG_DATE_RE = re.compile(r"(?m)^\s*-\s*(\d{4}-\d{2}-\d{2})\b")
_VALID_SUBJECTS = frozenset({"human", "k"})
_VALID_KINDS = frozenset({"week", "month", "quarter", "year"})

_DIMENSION_LABELS = {
    "rhythm_health": "作息与健康",
    "work_study": "工作与学习",
    "leisure_interest": "休闲与兴趣",
    "creation_growth": "创作与成长",
    "social_world": "社交与见闻",
    "relationship": "两人相处",
    "milestone": "重要节点",
    "other": "其他记录",
}


def _period_title(kind: str, key: str) -> str:
    if kind == "month" and len(key) == 7 and key[4] == "-":
        year, month = key[:4], int(key[5:7])
        return f"{year}年{month}月"
    if kind == "week" and "-W" in key:
        year, week = key.split("-W", 1)
        return f"{year}年 第{int(week)}周"
    if kind == "quarter" and "-Q" in key:
        year, q = key.split("-Q", 1)
        q_names = {"1": "第一季度", "2": "第二季度", "3": "第三季度", "4": "第四季度"}
        return f"{year}年 {q_names.get(q, 'Q' + q)}"
    if kind == "year" and len(key) == 4:
        return f"{key}年"
    return key


def _book_touch_dates(entry: dict[str, Any]) -> set[str]:
    dates: set[str] = set()
    updated = str(entry.get("updated_at") or "")[:10]
    if len(updated) == 10 and updated[4] == "-":
        dates.add(updated)
    for link in entry.get("maintenance_links") or ():
        if isinstance(link, dict):
            sd = str(link.get("source_date") or "")[:10]
            if len(sd) == 10 and sd[4] == "-":
                dates.add(sd)
    full = str(entry.get("body_full") or "")
    if "## 编辑记录" in full:
        log_part = full.split("## 编辑记录", 1)[1]
        for match in _EDIT_LOG_DATE_RE.finditer(log_part):
            dates.add(match.group(1))
    return dates


def _subject_book_index(subject_id: str) -> list[dict[str, Any]]:
    domain = "other" if subject_id == "human" else "self"
    entries = []
    for entry in books.catalog(domain):
        if entry.get("state", "active") != "active":
            continue
        entry_subject = str(entry.get("subject_id") or "")
        if domain == "other" and entry_subject != "human":
            continue
        if domain == "self" and entry_subject not in {"k", ""}:
            continue
        touches = sorted(_book_touch_dates(entry))
        if not touches:
            continue
        entries.append({
            "domain": domain,
            "name": str(entry["name"]),
            "updated_at": str(entry.get("updated_at") or "")[:10],
            "touches": touches,
        })
    return entries


def _subject_stats(subject_id: str, metadata: dict[str, Any]) -> dict[str, Any]:
    facts = metadata.get("facts")
    if not isinstance(facts, dict):
        return {}
    if subject_id == "human":
        return {
            k: v
            for k in ("sentinel", "habit_radar")
            if isinstance((v := facts.get(k)), dict) and v.get("available")
        }
    wander = facts.get("wander")
    if isinstance(wander, dict) and wander.get("available"):
        return {
            "wander": {
                "total_activities": wander.get("total_activities", 0),
                "active_days": wander.get("active_days", 0),
                "by_cluster": wander.get("by_cluster") or {},
                "top_activities": wander.get("top_activities") or [],
            }
        }
    return {}


def list_period_profile(
    *,
    subject_id: str = "human",
    period_kind: str = "month",
    limit: int = 24,
    memory_db_path: Path | None = None,
) -> dict[str, Any]:
    """Return chronological dual-subject period summaries, stats, and book links."""

    if subject_id not in _VALID_SUBJECTS:
        raise books.BookError("主体无效")
    if period_kind not in _VALID_KINDS:
        raise books.BookError("周期类型无效")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise books.BookError("周期数量范围无效")

    db_path = (memory_db_path or (books.ROOT / "events" / "memory_v2" / "memory_v2.db")).resolve()
    empty_counts = {k: 0 for k in ("week", "month", "quarter", "year")}
    if not db_path.is_file():
        return {
            "subject_id": subject_id,
            "period_kind": period_kind,
            "available_counts": empty_counts,
            "periods": [],
        }

    try:
        with closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True, timeout=15)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='period_summary_versions'"
            ).fetchone()
            if not has_table:
                return {
                    "subject_id": subject_id,
                    "period_kind": period_kind,
                    "available_counts": empty_counts,
                    "periods": [],
                }
            counts = dict(empty_counts)
            for row in conn.execute(
                "SELECT period_kind, COUNT(DISTINCT period_key) AS cnt "
                "FROM period_summary_versions "
                "WHERE namespace='mainline' AND date_basis='active_date' "
                "AND period_kind IN ('week', 'month', 'quarter', 'year') "
                "GROUP BY period_kind"
            ).fetchall():
                counts[str(row["period_kind"])] = int(row["cnt"])

            versions = conn.execute(
                "SELECT v.id, v.period_kind, v.period_key, v.date_from, v.date_to, "
                "v.metadata_json, v.created_at "
                "FROM period_summary_versions v "
                "JOIN ("
                "  SELECT namespace, period_kind, date_basis, period_key, MAX(revision) AS revision "
                "  FROM period_summary_versions "
                "  WHERE namespace='mainline' AND date_basis='active_date' AND period_kind=? "
                "  GROUP BY namespace, period_kind, date_basis, period_key"
                ") latest ON latest.namespace=v.namespace AND latest.period_kind=v.period_kind "
                "AND latest.date_basis=v.date_basis AND latest.period_key=v.period_key "
                "AND latest.revision=v.revision "
                "ORDER BY v.date_to DESC, v.period_key DESC LIMIT ?",
                (period_kind, limit),
            ).fetchall()

            book_entries = _subject_book_index(subject_id)
            periods: list[dict[str, Any]] = []
            for ver in versions:
                date_from = str(ver["date_from"])
                date_to = str(ver["date_to"])
                raw_meta = ver["metadata_json"] if "metadata_json" in ver.keys() else "{}"
                try:
                    metadata = json.loads(raw_meta or "{}")
                    if not isinstance(metadata, dict):
                        metadata = {}
                except (ValueError, TypeError):
                    metadata = {}

                item_rows = conn.execute(
                    "SELECT id, item_order, item_kind, summary, importance, confidence, attributes_json "
                    "FROM period_summary_items WHERE period_summary_id=? ORDER BY item_order",
                    (ver["id"],),
                ).fetchall()
                items: list[dict[str, Any]] = []
                for row in item_rows:
                    try:
                        attrs = json.loads(row["attributes_json"] or "{}")
                        if not isinstance(attrs, dict):
                            attrs = {}
                    except (ValueError, TypeError):
                        attrs = {}
                    item_subject = str(attrs.get("subject") or "")
                    if item_subject and item_subject not in {subject_id, "shared"}:
                        continue
                    dimension = str(attrs.get("dimension") or "other")
                    items.append({
                        "id": str(row["id"]),
                        "subject": item_subject or subject_id,
                        "is_shared": item_subject == "shared",
                        "dimension": dimension,
                        "dimension_label": _DIMENSION_LABELS.get(dimension, dimension),
                        "item_kind": str(row["item_kind"]),
                        "summary": str(row["summary"]),
                        "importance": float(row["importance"]),
                        "confidence": float(row["confidence"]),
                    })

                book_updates = [
                    {
                        "domain": entry["domain"],
                        "name": entry["name"],
                        "updated_at": entry["updated_at"],
                    }
                    for entry in book_entries
                    if any(date_from <= td <= date_to for td in entry["touches"])
                ][:12]

                periods.append({
                    "period_kind": str(ver["period_kind"]),
                    "period_key": str(ver["period_key"]),
                    "title": _period_title(str(ver["period_kind"]), str(ver["period_key"])),
                    "date_from": date_from,
                    "date_to": date_to,
                    "items": items,
                    "stats": _subject_stats(subject_id, metadata),
                    "book_updates": book_updates,
                })
    except (OSError, sqlite3.Error) as exc:
        raise books.BookError("时期记录暂时不可用") from exc

    return {
        "subject_id": subject_id,
        "period_kind": period_kind,
        "available_counts": counts,
        "periods": periods,
    }


__all__ = ["list_period_profile"]
