"""Day-stable ZONE_PREFIX neuron rendering the latest completed natural week.

This projection is strictly objective: facts, timeframe, source, and missing
coverage caveats only, with whole-bullet selection and zero mid-sentence clipping.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Mapping, Sequence


_BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _default_db_path() -> Path:
    return _BACKEND_ROOT / "events" / "memory_v2" / "memory_v2.db"


def _compact_stats_line(
    metadata: Mapping[str, Any],
    allowed_subjects: set[str],
) -> str:
    facts = metadata.get("facts")
    if not isinstance(facts, Mapping):
        return ""
    parts: list[str] = []
    if "human" in allowed_subjects:
        sentinel = facts.get("sentinel")
        if isinstance(sentinel, Mapping) and sentinel.get("available") and sentinel.get("summary_days", 0) > 0:
            subparts: list[str] = []
            sleep = sentinel.get("sleep")
            if isinstance(sleep, Mapping) and "avg_hours" in sleep:
                subparts.append(f"睡眠{sleep['observed_days']}天均{sleep['avg_hours']}h")
            steps = sentinel.get("steps")
            if isinstance(steps, Mapping) and "avg" in steps:
                subparts.append(f"均{steps['avg']}步/外出{steps['outing_days']}天")
            if subparts:
                parts.append("人类伙伴设备记录(" + "、".join(subparts) + ")")
    if "k" in allowed_subjects:
        wander = facts.get("wander")
        if isinstance(wander, Mapping) and wander.get("available") and wander.get("total_activities", 0) > 0:
            labels = {
                "music": "听歌",
                "gaming": "游戏",
                "reading": "阅读",
                "creation": "创作",
                "social_world": "社交见闻",
                "care_reflection": "守护自省",
            }
            by_cluster = wander.get("by_cluster") or {}
            top = "、".join(
                f"{labels.get(k, k)}{v}次"
                for k, v in sorted(by_cluster.items(), key=lambda kv: -kv[1])[:4]
                if v > 0
            )
            parts.append(
                f"K漫想{wander['total_activities']}次"
                + (f"({top})" if top else "")
            )
    if not parts:
        return ""
    return "（客观统计参考：" + "；".join(parts) + "；未覆盖天数与设备用途均保留未知）"


def read_recent_period_context(
    *,
    subject_ids: Sequence[str] = ("human", "k", "shared"),
    memory_db_path: str | Path | None = None,
    max_items_per_subject: int = 4,
    max_chars: int = 1200,
) -> str:
    """Read the latest completed weekly overview without calling models or truncating sentences."""

    if max_chars <= 0 or max_items_per_subject <= 0:
        return ""
    db_path = Path(memory_db_path).resolve() if memory_db_path else _default_db_path()
    if not db_path.is_file():
        return ""

    allowed = {str(item) for item in subject_ids if item}
    if not allowed:
        return ""

    try:
        with closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True, timeout=15)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='period_summary_versions'"
            ).fetchone()
            if not has_table:
                return ""
            version = conn.execute(
                "SELECT id, period_key, date_from, date_to, metadata_json "
                "FROM period_summary_versions "
                "WHERE namespace='mainline' AND period_kind='week' AND date_basis='active_date' "
                "ORDER BY date_to DESC, revision DESC LIMIT 1"
            ).fetchone()
            if version is None:
                return ""
            items = conn.execute(
                "SELECT item_order, summary, importance, attributes_json "
                "FROM period_summary_items WHERE period_summary_id=? "
                "ORDER BY importance DESC, item_order ASC",
                (version["id"],),
            ).fetchall()
    except (OSError, sqlite3.Error):
        return ""

    if not items:
        return ""

    by_subject: dict[str, list[tuple[int, str]]] = {"human": [], "k": [], "shared": []}
    for row in items:
        try:
            attrs = json.loads(row["attributes_json"] or "{}")
            subject = str(attrs.get("subject") or "") if isinstance(attrs, Mapping) else ""
        except (ValueError, TypeError):
            subject = ""
        if subject not in allowed:
            continue
        bucket = by_subject.get(subject)
        if bucket is not None and len(bucket) < max_items_per_subject:
            summary = str(row["summary"] or "").strip()
            if summary:
                bucket.append((int(row["item_order"]), summary))

    section_defs = (
        ("human", "人类伙伴近期情况："),
        ("k", "K近期机生活重心："),
        ("shared", "近期共同脉络："),
    )
    header = (
        f"[近期阶段客观概况｜最近已完成自然周 {version['period_key']}"
        f"（{version['date_from']}至{version['date_to']}），来自记忆库已核实记录，非今日实时状态]"
    )

    try:
        metadata = json.loads(version["metadata_json"] or "{}")
        if not isinstance(metadata, Mapping):
            metadata = {}
    except (ValueError, TypeError):
        metadata = {}

    lines: list[str] = [header]
    bullet_count = 0

    for subject, heading in section_defs:
        if subject not in allowed or not by_subject[subject]:
            continue
        ordered_bullets = [text for _, text in sorted(by_subject[subject], key=lambda item: item[0])]
        # Tentatively add the heading only if at least one complete bullet fits cleanly.
        for idx, bullet in enumerate(ordered_bullets):
            line = f"- {bullet}"
            addition = [heading, line] if idx == 0 else [line]
            projected = "\n".join((*lines, *addition))
            if len(projected) > max_chars:
                break
            lines.extend(addition)
            bullet_count += 1

    if bullet_count == 0:
        return ""

    stats_line = _compact_stats_line(metadata, allowed)
    if stats_line:
        projected = "\n".join((*lines, stats_line))
        if len(projected) <= max_chars:
            lines.append(stats_line)

    return "\n".join(lines)


__all__ = ["read_recent_period_context"]
