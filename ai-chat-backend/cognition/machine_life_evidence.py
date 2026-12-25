"""Daily read-only evidence over AI's broader autonomous machine-life clusters."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Callable

from . import books


_UNEXECUTED_PREFIX = "本次尚未执行就结束"

READING_ACTIVITY_TYPES = frozenset({"browse_bookmarks"})
CREATION_ACTIVITY_TYPES = frozenset({
    "visit_workshop",
    "workshop_create",
    "workshop_continue",
    "workshop_history",
    "keyword_expansion",
})
SOCIAL_WORLD_ACTIVITY_TYPES = frozenset({
    "browse_social_feed",
    "browse_news",
    "browse_xiaohongshu",
    "check_xiaohongshu_interactions",
})

_CLUSTER_META: dict[str, tuple[str, str]] = {
    **{
        t: ("reading_experience", "AI 的阅读与书柜活动记录；作品内容不等于现实事实")
        for t in READING_ACTIVITY_TYPES
    },
    **{
        t: ("creation_experience", "AI 的工坊创作与灵感延展记录")
        for t in CREATION_ACTIVITY_TYPES
    },
    **{
        t: ("social_world_experience", "AI 的机生活社交与见闻记录；单次记录不等于长期偏好")
        for t in SOCIAL_WORLD_ACTIVITY_TYPES
    },
}


def machine_life_evidence_for_day(
    source_date: str,
    *,
    wander_db_path: Path | None = None,
    event_lookup: Callable[[str], dict | None] | None = None,
) -> list[dict]:
    """Collect reading, creative, and social-world wander activities for one active day."""

    path = wander_db_path or (books.ROOT / "events" / "wander_runtime.db")
    if not path.is_file():
        return []

    from wander_manager.runtime_store import WanderRuntimeStore

    store = WanderRuntimeStore(path)
    if event_lookup is None and wander_db_path is None:
        try:
            from event_chronicle import get_global_chronicle
            event_lookup = get_global_chronicle().get_message_by_msg_id
        except Exception:
            event_lookup = None

    event_cache: dict[str, dict | None] = {}

    def activity_event(activity_id: str) -> dict | None:
        if activity_id not in event_cache:
            event = event_lookup("activity_event_" + activity_id) if event_lookup else None
            if not event:
                pending = store.get_activity_event_projection(activity_id)
                if pending:
                    event = {
                        "active_date": pending["active_date"],
                        "pending_projection": pending["status"] != "sent",
                    }
            event_cache[activity_id] = event
        return event_cache[activity_id]

    target_types = tuple(sorted(_CLUSTER_META))
    placeholders = ",".join("?" for _ in target_types)
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=15)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='wander_activities'"
            ).fetchone()
            if not has_table:
                return []
            rows = conn.execute(
                "SELECT activity_id, run_id, activity_type, state, reason, summary, "
                "next_inclination_note, ended_at, created_at "
                "FROM wander_activities "
                f"WHERE activity_type IN ({placeholders}) "
                "AND state IN ('completed', 'aborted', 'interrupted') "
                "ORDER BY created_at, activity_id",
                target_types,
            ).fetchall()
    except (OSError, sqlite3.Error):
        return []

    evidence: list[dict] = []
    for row in rows:
        summary = str(row["summary"] or "").strip()
        if not summary or summary.startswith(_UNEXECUTED_PREFIX):
            continue
        activity_id = str(row["activity_id"])
        act_type = str(row["activity_type"])
        source_kind, identity_basis = _CLUSTER_META[act_type]
        event = activity_event(activity_id)
        if event and event.get("active_date"):
            item_date = str(event["active_date"])
            date_basis = "activity_event_active_date"
        else:
            raw_ts = str(row["ended_at"] or row["created_at"] or "")
            item_date = raw_ts[:10]
            date_basis = "wander_activity_calendar_date"
        if item_date != source_date:
            continue

        payload = {
            "activity_type": act_type,
            "activity_id": activity_id,
            "date_basis": date_basis,
            "state": str(row["state"] or ""),
            "summary": summary,
            **({"reason": str(row["reason"]).strip()} if str(row["reason"] or "").strip() else {}),
            **(
                {"next_inclination": str(row["next_inclination_note"]).strip()}
                if str(row["next_inclination_note"] or "").strip()
                else {}
            ),
        }
        evidence.append({
            "id": f"machine-life:{source_kind}:{activity_id}",
            "speaker": "k",
            "source_kind": source_kind,
            "timestamp": str(row["ended_at"] or row["created_at"] or f"{source_date}T12:00:00+08:00"),
            "active_date": item_date,
            "origin_activity_id": activity_id,
            "origin_run_id": str(row["run_id"] or ""),
            "identity_basis": identity_basis,
            "text": json.dumps(payload, ensure_ascii=False),
        })
    return evidence


__all__ = [
    "CREATION_ACTIVITY_TYPES",
    "READING_ACTIVITY_TYPES",
    "SOCIAL_WORLD_ACTIVITY_TYPES",
    "machine_life_evidence_for_day",
]
