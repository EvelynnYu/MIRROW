"""Read-only projection of one completed Memory V2 active day.

The immutable day settlement is the compact factual skeleton used by both the
cross-day handoff and the event-chronicle UI.  This module never creates or
migrates a Memory V2 database: missing, old or unavailable stores simply
return ``None`` so callers can use their authoritative raw fallback.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence



def _configured_paths() -> tuple[Path, ...]:
    raw = (
        os.environ.get("MIRROW_MEMORY_V2_DBS", "").strip()
        or os.environ.get("MIRROW_MEMORY_V2_SHADOW_DBS", "").strip()
    )
    return tuple(
        Path(value).resolve()
        for value in raw.split(os.pathsep)
        if value.strip()
    )


def _connect_read_only(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def render_k_facing_summary(value: Any) -> str:
    """Render model-derived aliases for AI without touching quoted raw text."""

    from .perspective import render_aliases
    return render_aliases(value).strip()


def _latest_settlement(connection: sqlite3.Connection, active_date: str) -> Optional[dict]:
    from .repair_batches import current_settlement_clause
    row = connection.execute(
        "SELECT s.* FROM day_settlements s WHERE active_date=? AND " + current_settlement_clause(connection) +
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (active_date,),
    ).fetchone()
    return dict(row) if row is not None else None


def _event_rows(
    connection: sqlite3.Connection,
    settlement_id: str,
    item_order: int,
) -> list[dict]:
    rows = connection.execute(
        """
        SELECT
            link.event_order,
            event.id AS event_id,
            event.importance,
            event.emotional_weight,
            event.summary AS event_summary,
            source.message_id,
            source.session_id,
            source.source_ts,
            source.source_role,
            source.source_kind,
            source.scene_id,
            source.source_order,
            COALESCE((
                SELECT status.status
                FROM event_status_log AS status
                WHERE status.event_id=event.id
                ORDER BY status.created_at DESC, status.id DESC
                LIMIT 1
            ), 'active') AS current_status
        FROM day_compact_item_events AS link
        JOIN events AS event ON event.id=link.event_id
        LEFT JOIN event_sources AS source ON source.event_id=event.id
        WHERE link.settlement_id=? AND link.item_order=?
        ORDER BY link.event_order, source.source_order, source.source_ts
        """,
        (settlement_id, int(item_order)),
    ).fetchall()
    return [dict(row) for row in rows if str(row["current_status"] or "") == "active"]


def _dedupe(values: Iterable[Any]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value or "").strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def _load_from_connection(
    connection: sqlite3.Connection,
    active_date: str,
    authority_source=None,
) -> Optional[dict]:
    settlement = _latest_settlement(connection, active_date)
    if settlement is None:
        return None
    compact_rows = connection.execute(
        "SELECT item_order,summary FROM day_compact_items "
        "WHERE settlement_id=? ORDER BY item_order",
        (settlement["id"],),
    ).fetchall()
    items: list[dict] = []
    from .day_progress import read_progress, supplement
    from .source_reviews import compact_review_patches, apply_compact_excerpts
    progress = read_progress(connection, active_date, authority_source)
    patches = compact_review_patches(connection, settlement['id'], authority_source)
    seen_progress = set()
    selected = set()
    for compact in compact_rows:
        event_rows = _event_rows(
            connection,
            str(settlement["id"]),
            int(compact["item_order"]),
        )
        event_ids = _dedupe(row.get("event_id") for row in event_rows)
        if not event_ids:
            continue
        selected.update(event_ids)
        source_ts = _dedupe(row.get("source_ts") for row in event_rows)
        message_ids = _dedupe(row.get("message_id") for row in event_rows)
        scene_ids = _dedupe(row.get("scene_id") for row in event_rows)
        importance = max(
            (float(row.get("importance") or 0.0) for row in event_rows),
            default=0.0,
        )
        emotional_weight = max(
            (abs(float(row.get("emotional_weight") or 0.0)) for row in event_rows),
            default=0.0,
        )
        items.append({
            "order": int(compact["item_order"]),
            "summary": render_k_facing_summary(supplement(
                apply_compact_excerpts(compact["summary"], compact["item_order"], event_ids, patches),
                event_ids, progress, seen_progress)),
            "event_ids": event_ids,
            "event_count": len(event_ids),
            "message_ids": message_ids,
            "source_count": len(message_ids),
            "scene_ids": scene_ids,
            "start_ts": min(source_ts) if source_ts else "",
            "end_ts": max(source_ts) if source_ts else "",
            "importance": round(importance, 4),
            "emotional_weight": round(emotional_weight, 4),
            "vividness": round(importance + emotional_weight * 1.35, 4),
        })
    for eid, event in progress.items():
        if eid in selected:
            continue
        summary = render_k_facing_summary(supplement('', [eid], progress, seen_progress))
        if summary:
            progress_ids = _dedupe(c['source_message_id'] for c in event['changes'])
            progress_times = [c['reported_at'] for c in event['changes']]
            items.append({'order': len(compact_rows) + len(items), 'summary': summary,
                'event_ids': [eid], 'event_count': 1, 'message_ids': progress_ids,
                'source_count': len(progress_ids), 'scene_ids': [],
                'start_ts': min(progress_times), 'end_ts': max(progress_times),
                'importance': 0.0, 'emotional_weight': 0.0, 'vividness': 0.0})
    if not items:
        return None
    items.sort(key=lambda item: (item.get("start_ts") or "", item["order"]))
    return {
        "active_date": active_date,
        "settlement_id": str(settlement["id"]),
        "created_at": str(settlement.get("created_at") or ""),
        "items": items,
        "source_bound_progress": [c for e in progress.values() for c in e['changes']],
    }


def load_day_compact_projection(
    active_date: str,
    *,
    memory_paths: Optional[Sequence[Path | str]] = None,
    authority_source=None,
) -> Optional[dict]:
    """Return the newest valid compact projection across configured stores."""

    day = str(active_date or "")[:10]
    if not day:
        return None
    paths = tuple(Path(path).resolve() for path in memory_paths) if memory_paths is not None else _configured_paths()
    from .conversation_source import ConversationSourceError
    candidates: list[dict] = []
    for path in paths:
        if not path.is_file():
            continue
        try:
            with closing(_connect_read_only(path)) as connection:
                projection = _load_from_connection(connection, day, authority_source)
            if projection is not None:
                if authority_source is not None:
                    from .day_repair import day_authority_digest
                    from .day_source_coverage import inspect_day_source_coverage
                    from .scene_planner import planner_for_ingest
                    planner = planner_for_ingest(authority_source, memory_db_path=path)
                    current = planner.plan_active_date(day)
                    coverage = inspect_day_source_coverage(
                        path, current, source_namespace=planner.config.source_namespace,
                        authority_digest=day_authority_digest(current),
                    )
                    # Repair receipts prove replacement events, not that the
                    # old immutable compact was regenerated from those events.
                    if coverage.source_changed:
                        continue
                    if coverage.repaired_complete:
                        from .day_settlement_lineage import current_day_source_digest
                        with closing(_connect_read_only(path)) as connection:
                            receipt = connection.execute('SELECT * FROM day_settlements WHERE id=?',
                                                         (projection['settlement_id'],)).fetchone()
                            current_digest = (current_day_source_digest(connection, receipt['source_namespace'], day,
                                assembler_version=receipt['assembler_version'])[0] if receipt else None)
                        if receipt is None or receipt['source_digest'] != current_digest:
                            continue
                candidates.append(projection)
        except (OSError, sqlite3.Error, ValueError, ConversationSourceError):
            continue
    if not candidates:
        return None
    return max(candidates, key=lambda item: (item.get("created_at") or "", item.get("settlement_id") or ""))


__all__ = ["load_day_compact_projection", "render_k_facing_summary"]
