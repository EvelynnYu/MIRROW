"""Consumer-safe in-place compaction for Wander runtime audit payloads.

Shrinks redundant large prompt dumps inside ``wander_decisions.input_context``
on settled, older terminal runs while preserving decision identity, ordering,
model outputs, error statuses, idempotency rows, and all ``source_payload``
facts.
"""

from __future__ import annotations

from contextlib import closing
import hashlib
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

COMPACTABLE_INPUT_KEYS: tuple[str, ...] = (
    "system",
    "context",
    "runtime",
    "user",
    "instruction",
    "continuation",
)
TERMINAL_RUN_STATES: frozenset[str] = frozenset({"completed", "interrupted", "aborted", "failed"})
TERMINAL_DELIVERY_STATUSES: frozenset[str] = frozenset({"sent", "not_requested", "skipped", "cancelled"})


def sqlite_total_bytes(db_path: Path) -> int:
    """Return combined byte size of the SQLite file plus active -wal/-shm sidecars."""
    total = 0
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(f"{db_path}{suffix}")
        if candidate.is_file():
            total += candidate.stat().st_size
    return total


def _parse_naive_local_iso(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone().replace(tzinfo=None)
    return dt


def _collect_excluded_run_ids(conn: sqlite3.Connection) -> set[str]:
    """Return run_ids that must remain untouched due to non-terminal or pending state."""
    excluded: set[str] = set()
    for run_id, state in conn.execute("SELECT run_id, state FROM wander_runs"):
        if state not in TERMINAL_RUN_STATES:
            excluded.add(str(run_id))
    for (run_id, status) in conn.execute("SELECT DISTINCT run_id, status FROM wander_deliveries"):
        if status not in TERMINAL_DELIVERY_STATUSES:
            excluded.add(str(run_id))
    for (run_id,) in conn.execute(
        "SELECT DISTINCT a.run_id "
        "FROM wander_event_projections ep "
        "JOIN wander_activities a ON a.activity_id = ep.activity_id "
        "WHERE ep.status != 'sent'"
    ):
        excluded.add(str(run_id))
    for (run_id,) in conn.execute(
        "SELECT DISTINCT run_id FROM wander_self_book_candidates WHERE status = 'pending'"
    ):
        excluded.add(str(run_id))
    return excluded


def _compact_input_context_json(
    raw_json: str,
    *,
    min_field_bytes: int,
) -> tuple[str | None, int, int]:
    """Return compacted JSON string and per-field counters, or None when unchanged."""
    try:
        parsed = json.loads(raw_json)
    except (TypeError, ValueError):
        return None, 0, 0
    if not isinstance(parsed, dict):
        return None, 0, 0

    existing_stubs = parsed.get("_compacted_prompt_keys")
    stubs: dict[str, Any] = dict(existing_stubs) if isinstance(existing_stubs, dict) else {}
    stripped_fields = 0
    saved_bytes = 0

    for key in COMPACTABLE_INPUT_KEYS:
        if key not in parsed:
            continue
        value = parsed[key]
        canonical = (
            value
            if isinstance(value, str)
            else json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
        )
        encoded_json = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        if len(encoded_json) <= min_field_bytes:
            continue
        canonical_bytes = canonical.encode("utf-8")
        stubs[key] = {
            "chars": len(canonical),
            "sha256_prefix": hashlib.sha256(canonical_bytes).hexdigest()[:12],
        }
        parsed.pop(key)
        stripped_fields += 1
        saved_bytes += len(encoded_json)

    if not stripped_fields:
        return None, 0, 0

    parsed["_compacted_prompt_keys"] = stubs
    compacted_text = json.dumps(parsed, ensure_ascii=False, sort_keys=True, default=str)
    return compacted_text, stripped_fields, saved_bytes


def compact_wander_decisions(
    db_path: str | Path,
    *,
    keep_recent_days: int = 7,
    min_field_bytes: int = 256,
    dry_run: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compact redundant prompt dumps in ``wander_decisions.input_context`` in place."""
    if keep_recent_days < 0:
        raise ValueError("keep_recent_days must be non-negative")
    if min_field_bytes < 0:
        raise ValueError("min_field_bytes must be non-negative")

    path = Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(f"wander runtime DB not found: {path}")

    ref_now = now or datetime.now()
    if ref_now.tzinfo is not None:
        ref_now = ref_now.astimezone().replace(tzinfo=None)
    cutoff_dt = ref_now - timedelta(days=keep_recent_days)

    before_bytes = sqlite_total_bytes(path)
    total_rows = 0
    excluded_run_rows = 0
    recent_rows = 0
    already_compact_rows = 0
    updated_rows = 0
    stripped_fields = 0
    before_payload_bytes = 0
    after_payload_bytes = 0
    updates: list[tuple[str, str]] = []

    with closing(sqlite3.connect(path, timeout=30)) as conn:
        excluded_runs = _collect_excluded_run_ids(conn)
        rows = conn.execute(
            "SELECT decision_id, run_id, created_at, input_context FROM wander_decisions"
        ).fetchall()
        for decision_id, run_id, created_at, input_context in rows:
            total_rows += 1
            raw_text = str(input_context or "")
            raw_len = len(raw_text.encode("utf-8"))
            before_payload_bytes += raw_len

            if str(run_id) in excluded_runs:
                excluded_run_rows += 1
                after_payload_bytes += raw_len
                continue

            if keep_recent_days > 0:
                row_dt = _parse_naive_local_iso(created_at)
                if row_dt is None or row_dt >= cutoff_dt:
                    recent_rows += 1
                    after_payload_bytes += raw_len
                    continue

            compacted_text, field_count, _saved = _compact_input_context_json(
                raw_text,
                min_field_bytes=min_field_bytes,
            )
            if compacted_text is None:
                already_compact_rows += 1
                after_payload_bytes += raw_len
                continue

            updated_rows += 1
            stripped_fields += field_count
            after_payload_bytes += len(compacted_text.encode("utf-8"))
            updates.append((compacted_text, str(decision_id)))

        if not dry_run and updates:
            with conn:
                for start in range(0, len(updates), 1000):
                    conn.executemany(
                        "UPDATE wander_decisions SET input_context=? WHERE decision_id=?",
                        updates[start : start + 1000],
                    )
            mode_row = conn.execute("PRAGMA auto_vacuum").fetchone()
            if mode_row and int(mode_row[0]) == 2:
                conn.execute("PRAGMA incremental_vacuum")

    return {
        "db_path": str(path),
        "dry_run": bool(dry_run),
        "keep_recent_days": keep_recent_days,
        "excluded_runs": len(excluded_runs),
        "total_rows": total_rows,
        "excluded_run_rows": excluded_run_rows,
        "recent_rows": recent_rows,
        "already_compact_rows": already_compact_rows,
        "updated_rows": updated_rows,
        "stripped_fields": stripped_fields,
        "before_payload_bytes": before_payload_bytes,
        "after_payload_bytes": after_payload_bytes,
        "before_file_bytes": before_bytes,
        "after_file_bytes": sqlite_total_bytes(path),
    }


def migrate_to_incremental_auto_vacuum(
    db_path: str | Path,
    *,
    vacuum_even_if_enabled: bool = True,
) -> dict[str, Any]:
    """Offline helper: switch SQLite DB to INCREMENTAL auto_vacuum and run VACUUM."""
    path = Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(f"SQLite DB not found: {path}")

    before_bytes = sqlite_total_bytes(path)
    conn = sqlite3.connect(path, timeout=30)
    try:
        conn.isolation_level = None
        before_mode = int(conn.execute("PRAGMA auto_vacuum").fetchone()[0])
        freelist = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
        if before_mode != 2:
            conn.execute("PRAGMA auto_vacuum = INCREMENTAL")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        vacuumed = False
        if before_mode != 2 or freelist > 0 or vacuum_even_if_enabled:
            conn.execute("VACUUM")
            vacuumed = True
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        after_mode = int(conn.execute("PRAGMA auto_vacuum").fetchone()[0])
        chk = conn.execute("PRAGMA integrity_check").fetchone()
        integrity_ok = bool(chk and str(chk[0]).casefold() == "ok")
    finally:
        conn.close()

    return {
        "db_path": str(path),
        "before_auto_vacuum": before_mode,
        "after_auto_vacuum": after_mode,
        "vacuumed": vacuumed,
        "integrity_ok": integrity_ok,
        "before_file_bytes": before_bytes,
        "after_file_bytes": sqlite_total_bytes(path),
    }


__all__ = [
    "COMPACTABLE_INPUT_KEYS",
    "TERMINAL_DELIVERY_STATUSES",
    "TERMINAL_RUN_STATES",
    "compact_wander_decisions",
    "migrate_to_incremental_auto_vacuum",
]
