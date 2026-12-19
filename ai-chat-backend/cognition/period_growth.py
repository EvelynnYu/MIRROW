"""Boundary-triggered period summary background for periodic self/other cognition."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from . import books


_SUBJECTS_BY_DOMAIN = {
    "self": frozenset({"k", "shared", ""}),
    "other": frozenset({"human", "shared"}),
}
_PERIOD_LABELS = {
    "month": "月度整理",
    "quarter": "季度整理",
}
_SUBJECT_LABELS = {
    "human": "人类伙伴",
    "k": "K",
    "shared": "共同主线",
}


def due_period_background(
    source_date: str,
    domain: str,
    *,
    memory_db_path: Path | None = None,
    lookback_days: int = 7,
) -> list[dict[str, Any]]:
    """Return recently closed month/quarter period items for self/other cognition digestion."""

    allowed_subjects = _SUBJECTS_BY_DOMAIN.get(domain)
    if not allowed_subjects:
        return []
    try:
        ref_day = date.fromisoformat(source_date)
    except ValueError:
        return []
    if lookback_days < 0:
        return []

    db_path = (memory_db_path or (books.ROOT / "events" / "memory_v2" / "memory_v2.db")).resolve()
    if not db_path.is_file():
        return []

    min_date_to = (ref_day - timedelta(days=lookback_days)).isoformat()
    try:
        with closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True, timeout=15)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='period_summary_versions'"
            ).fetchone()
            if not has_table:
                return []
            rows = conn.execute(
                "SELECT v.period_kind, v.period_key, v.date_from, v.date_to, "
                "i.id AS item_id, i.item_kind, i.summary, i.attributes_json "
                "FROM period_summary_versions v "
                "JOIN period_summary_items i ON i.period_summary_id = v.id "
                "JOIN ("
                "  SELECT namespace, period_kind, date_basis, period_key, MAX(revision) AS revision "
                "  FROM period_summary_versions "
                "  WHERE namespace='mainline' AND date_basis='active_date' "
                "    AND period_kind IN ('month', 'quarter') "
                "    AND date_to <= ? AND date_to >= ? "
                "  GROUP BY namespace, period_kind, date_basis, period_key"
                ") latest ON latest.namespace = v.namespace "
                "AND latest.period_kind = v.period_kind "
                "AND latest.date_basis = v.date_basis "
                "AND latest.period_key = v.period_key "
                "AND latest.revision = v.revision "
                "ORDER BY v.date_to DESC, v.period_kind, i.item_order",
                (source_date, min_date_to),
            ).fetchall()
    except (OSError, sqlite3.Error):
        return []

    evidence: list[dict[str, Any]] = []
    for row in rows:
        try:
            attrs = json.loads(row["attributes_json"] or "{}")
            subject = str(attrs.get("subject") or "") if isinstance(attrs, dict) else ""
        except (ValueError, TypeError):
            subject = ""
        if subject not in allowed_subjects:
            continue
        p_label = _PERIOD_LABELS.get(str(row["period_kind"]), str(row["period_kind"]))
        s_label = _SUBJECT_LABELS.get(subject, "阶段要点")
        evidence.append({
            "id": f"period-summary:{row['period_kind']}:{row['period_key']}:{row['item_id']}",
            "speaker": "period_summary",
            "source_kind": "period_summary_background",
            "timestamp": f"{row['date_to']}T23:59:59+08:00",
            "active_date": str(row["date_to"]),
            "identity_basis": "近期已完成时期事实汇总（导航背景，非单日原话；修订已有认识时须保留旧时期基线与时间锚点）",
            "text": f"[{p_label} {row['date_from']}~{row['date_to']}｜{s_label}] {str(row['summary']).strip()}",
        })
    return evidence


__all__ = ["due_period_background"]
