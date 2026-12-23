"""Local, derived diagnostics for one Memory V2 recall turn.

The trace database is deliberately not a memory authority.  It keeps the
bounded recall result and the memory-only context snapshot needed to explain
what K could see for one persisted reply.  Feedback is append-only evaluation
data and never mutates events, cognition, Affect, or Open Loop.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import monotonic
from typing import Any, Mapping, Sequence


TRACE_SCHEMA_VERSION = 5
TRACE_PIPELINE_VERSION = "memory-v2-dialogue-evidence-v8"
TRACE_PROJECTION_VERSION = "memory-v2-source-representatives-v7"
TRACE_INDEX_VERSION = "memory-v2-recall-two-lane-v3"
TRACE_FEEDBACK_LABELS = frozenset(
    {"accurate", "missed", "wrong_or_crossed", "too_much"}
)

_MAX_JSON_CHARS = 512_000
_MAX_NOTE_CHARS = 1_000
_MAX_ELIMINATED_CANDIDATES = 20
_DEFAULT_RETENTION_DAYS = 7
_AUTO_PRUNE_INTERVAL_SECONDS = 86_400
_DERIVED_INJECTED_TEXT_SENTINEL = "__MIRROW_DERIVED_FROM_ACTUAL_SECTIONS_V1__"
_default_store_lock = threading.Lock()
_default_store: "MemoryRecallTraceStore | None" = None
_default_store_path: Path | None = None


def _default_retention_days() -> int:
    raw = os.environ.get("MIRROW_MEMORY_V2_TRACE_RETENTION_DAYS", "").strip()
    if not raw:
        return _DEFAULT_RETENTION_DAYS
    try:
        return max(1, int(raw))
    except ValueError:
        return _DEFAULT_RETENTION_DAYS


def _render_sections_text(sections: Sequence[Mapping[str, Any]]) -> str:
    text_blocks: list[str] = []
    for item in sections:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or "")
        text = str(item.get("text") or "")
        if not text.strip():
            continue
        text_blocks.append(f"[{name}]\n{text}")
    return "\n\n".join(text_blocks)


def _compact_injected_text(
    injected_text: str,
    actual_sections: Sequence[Mapping[str, Any]],
) -> str:
    if (
        actual_sections
        and injected_text
        and injected_text != _DERIVED_INJECTED_TEXT_SENTINEL
        and injected_text == _render_sections_text(actual_sections)
    ):
        return _DERIVED_INJECTED_TEXT_SENTINEL
    return injected_text


def _resolve_injected_text(
    raw_text: str,
    actual_sections: Sequence[Mapping[str, Any]],
) -> str:
    if raw_text == _DERIVED_INJECTED_TEXT_SENTINEL:
        return _render_sections_text(actual_sections)
    return raw_text

MEMORY_SECTION_NAMES = frozenset(
    {
        "memories",
        "cognition_brief",
        "world_book",
        "experience_recall",
        "self_book",
        "other_core",
        "other_details",
        "cognitive_core",
        "day_before_diary",
        "yesterday",
        "gap_diaries",
        "referenced_diary",
        "important_events",
        "emotion_self",
        "emotion_resonance",
        "open_loops_v2",
        "memory_v2",
        "self_awareness",
        }
)

_DDL = """
CREATE TABLE IF NOT EXISTS memory_recall_trace_meta (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    schema_version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_recall_traces (
    trace_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    finalized_at TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    user_message_id TEXT NOT NULL DEFAULT '',
    assistant_message_id TEXT NOT NULL DEFAULT '',
    reference_date TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'shadow',
    status TEXT NOT NULL,
    query_digest TEXT NOT NULL,
    pipeline_version TEXT NOT NULL,
    index_version TEXT NOT NULL,
    projection_version TEXT NOT NULL,
    metrics_json TEXT NOT NULL DEFAULT '{}',
    routing_json TEXT NOT NULL DEFAULT '{}',
    candidates_json TEXT NOT NULL DEFAULT '[]',
    evidence_json TEXT NOT NULL DEFAULT '{}',
    expected_projection_text TEXT NOT NULL DEFAULT '',
    actual_sections_json TEXT NOT NULL DEFAULT '[]',
    actual_injected_text TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_memory_recall_traces_assistant
ON memory_recall_traces(assistant_message_id);

CREATE INDEX IF NOT EXISTS idx_memory_recall_traces_user
ON memory_recall_traces(user_message_id);

CREATE TABLE IF NOT EXISTS memory_recall_candidate_details (
    trace_id TEXT NOT NULL,
    rank INTEGER NOT NULL,
    candidate_json TEXT NOT NULL,
    PRIMARY KEY(trace_id, rank),
    FOREIGN KEY(trace_id) REFERENCES memory_recall_traces(trace_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS memory_recall_feedback (
    feedback_id TEXT PRIMARY KEY,
    trace_id TEXT NOT NULL,
    label TEXT NOT NULL CHECK (
        label IN ('accurate', 'missed', 'wrong_or_crossed', 'too_much')
    ),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY(trace_id) REFERENCES memory_recall_traces(trace_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_memory_recall_feedback_trace
ON memory_recall_feedback(trace_id, created_at);

CREATE TABLE IF NOT EXISTS memory_recall_message_bindings (
    trace_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    binding_kind TEXT NOT NULL DEFAULT 'intermediate',
    ordinal INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    PRIMARY KEY(trace_id, message_id),
    FOREIGN KEY(trace_id) REFERENCES memory_recall_traces(trace_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_memory_recall_message_bindings_message
ON memory_recall_message_bindings(message_id);

CREATE TABLE IF NOT EXISTS memory_recall_search_attempts (
    attempt_id TEXT PRIMARY KEY,
    trace_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    query_digest TEXT NOT NULL,
    include_source_detail INTEGER NOT NULL DEFAULT 0,
    requested_limit INTEGER NOT NULL,
    reused INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    metrics_json TEXT NOT NULL DEFAULT '{}',
    projection_text TEXT NOT NULL DEFAULT '',
    UNIQUE(trace_id, ordinal),
    FOREIGN KEY(trace_id) REFERENCES memory_recall_traces(trace_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_memory_recall_search_attempts_trace
ON memory_recall_search_attempts(trace_id, ordinal);

CREATE INDEX IF NOT EXISTS idx_memory_recall_traces_created_at
ON memory_recall_traces(created_at);

CREATE TABLE IF NOT EXISTS memory_recall_turn_links (
    session_id TEXT NOT NULL,
    reply_message_id TEXT NOT NULL,
    user_message_id TEXT NOT NULL,
    binding_kind TEXT NOT NULL DEFAULT 'final',
    ordinal INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    PRIMARY KEY (session_id, reply_message_id, user_message_id)
);

CREATE INDEX IF NOT EXISTS idx_memory_recall_turn_links_reply
ON memory_recall_turn_links(session_id, reply_message_id);

CREATE INDEX IF NOT EXISTS idx_memory_recall_turn_links_user
ON memory_recall_turn_links(user_message_id);
"""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def query_digest(query_text: str) -> str:
    return hashlib.sha256(str(query_text or "").encode("utf-8")).hexdigest()


def default_trace_db_path() -> Path:
    backend_root = Path(__file__).resolve().parents[1]
    return Path(
        os.environ.get(
            "MIRROW_MEMORY_V2_TRACE_DB",
            str(backend_root / "events" / "memory_v2_diagnostics.db"),
        )
    ).resolve()


def trace_enabled() -> bool:
    return os.environ.get("MIRROW_MEMORY_V2_TRACE", "1").strip().casefold() not in {
        "0",
        "false",
        "no",
        "off",
    }


def get_default_trace_store() -> "MemoryRecallTraceStore":
    global _default_store, _default_store_path
    path = default_trace_db_path()
    with _default_store_lock:
        if _default_store is None or _default_store_path != path:
            _default_store = MemoryRecallTraceStore(path)
            _default_store_path = path
        return _default_store


def _redact(value: Any) -> Any:
    try:
        from context_inspection import redact

        return redact(value)
    except Exception:
        return value


def _json_text(value: Any, *, max_chars: int | None = _MAX_JSON_CHARS) -> str:
    encoded = json.dumps(
        _redact(value), ensure_ascii=False, separators=(",", ":"), default=str
    )
    if max_chars is not None and len(encoded) > max_chars:
        raise ValueError("memory recall diagnostic payload exceeds its local bound")
    return encoded


def _decode_json(value: str, fallback: Any) -> Any:
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return fallback


class MemoryRecallTraceStore:
    """Small connection-per-operation store for local recall diagnostics."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._prune_lock = threading.Lock()
        self._last_prune_monotonic: float = 0.0
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 15000")
        return connection

    @staticmethod
    def _backfill_turn_links(connection: sqlite3.Connection) -> None:
        connection.execute(
            "INSERT OR IGNORE INTO memory_recall_turn_links "
            "(session_id, reply_message_id, user_message_id, binding_kind, ordinal, created_at) "
            "SELECT COALESCE(t.session_id, ''), b.message_id, t.user_message_id, "
            "COALESCE(b.binding_kind, 'intermediate'), COALESCE(b.ordinal, 0), "
            "CASE WHEN COALESCE(b.created_at, '') <> '' THEN b.created_at ELSE t.created_at END "
            "FROM memory_recall_message_bindings AS b "
            "JOIN memory_recall_traces AS t ON t.trace_id = b.trace_id "
            "WHERE COALESCE(b.message_id, '') <> '' AND COALESCE(t.user_message_id, '') <> ''"
        )
        connection.execute(
            "INSERT OR IGNORE INTO memory_recall_turn_links "
            "(session_id, reply_message_id, user_message_id, binding_kind, ordinal, created_at) "
            "SELECT COALESCE(session_id, ''), assistant_message_id, user_message_id, "
            "'final', 0, created_at "
            "FROM memory_recall_traces "
            "WHERE COALESCE(assistant_message_id, '') <> '' AND COALESCE(user_message_id, '') <> ''"
        )

    @staticmethod
    def _upsert_turn_link(
        connection: sqlite3.Connection,
        *,
        session_id: str,
        reply_message_id: str,
        user_message_id: str,
        binding_kind: str,
        ordinal: int,
        created_at: str,
    ) -> None:
        clean_reply = str(reply_message_id or "").strip()
        clean_user = str(user_message_id or "").strip()
        if not clean_reply or not clean_user:
            return
        connection.execute(
            "INSERT OR IGNORE INTO memory_recall_turn_links "
            "(session_id, reply_message_id, user_message_id, binding_kind, ordinal, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (str(session_id or ""), clean_reply, clean_user, binding_kind, int(ordinal), created_at),
        )

    def _initialize(self) -> None:
        now = _utc_now()
        with closing(self._connect()) as connection, connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(_DDL)
            row = connection.execute(
                "SELECT schema_version FROM memory_recall_trace_meta WHERE singleton = 1"
            ).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO memory_recall_trace_meta "
                    "(singleton, schema_version, created_at, updated_at) "
                    "VALUES (1, ?, ?, ?)",
                    (TRACE_SCHEMA_VERSION, now, now),
                )
            elif int(row["schema_version"]) in {1, 2, 3, 4}:
                columns = {
                    str(item["name"])
                    for item in connection.execute(
                        "PRAGMA table_info(memory_recall_traces)"
                    ).fetchall()
                }
                if "index_version" not in columns:
                    connection.execute(
                        "ALTER TABLE memory_recall_traces ADD COLUMN "
                        "index_version TEXT NOT NULL DEFAULT 'memory-v2-recall-fts-v1'"
                    )
                self._backfill_turn_links(connection)
                connection.execute(
                    "UPDATE memory_recall_trace_meta SET schema_version = ?, updated_at = ? "
                    "WHERE singleton = 1",
                    (TRACE_SCHEMA_VERSION, now),
                )
            elif int(row["schema_version"]) != TRACE_SCHEMA_VERSION:
                raise RuntimeError("unsupported memory recall trace schema version")

    @staticmethod
    def _bound_candidates(candidates: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
        """Retain every selected/non-eliminated item and at most top 20 eliminated rows."""
        kept: list[Mapping[str, Any]] = []
        eliminated_count = 0
        for row in candidates:
            if row.get("decision") == "eliminated":
                if eliminated_count >= _MAX_ELIMINATED_CANDIDATES:
                    continue
                eliminated_count += 1
            kept.append(row)
        return kept

    def _maybe_prune_old_traces(self, *, keep_days: int | None = None) -> None:
        days = _default_retention_days() if keep_days is None else int(keep_days)
        if days <= 0:
            return
        now = monotonic()
        with self._prune_lock:
            if self._last_prune_monotonic and (now - self._last_prune_monotonic) < _AUTO_PRUNE_INTERVAL_SECONDS:
                return
            self._last_prune_monotonic = now
        try:
            self.prune_old_traces(keep_days=days, vacuum=False)
        except Exception:
            pass

    def prune_old_traces(self, *, keep_days: int | None = None, vacuum: bool = False) -> int:
        """Delete recall traces (and cascaded children via FK) older than keep_days.

        Permanent user-reply turn links and feedback-labeled traces are preserved.
        """
        days = _default_retention_days() if keep_days is None else int(keep_days)
        if days <= 0:
            return 0
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(
            timespec="milliseconds"
        )
        deleted = 0
        with closing(self._connect()) as connection:
            with connection:
                self._backfill_turn_links(connection)
            while True:
                rows = connection.execute(
                    "SELECT trace_id FROM memory_recall_traces "
                    "WHERE created_at < ? "
                    "AND NOT EXISTS ("
                    "SELECT 1 FROM memory_recall_feedback f "
                    "WHERE f.trace_id = memory_recall_traces.trace_id"
                    ") LIMIT 2000",
                    (cutoff,),
                ).fetchall()
                if not rows:
                    break
                trace_ids = [str(row["trace_id"]) for row in rows]
                placeholders = ",".join("?" for _ in trace_ids)
                with connection:
                    cursor = connection.execute(
                        f"DELETE FROM memory_recall_traces "
                        f"WHERE trace_id IN ({placeholders}) "
                        f"AND NOT EXISTS ("
                        f"SELECT 1 FROM memory_recall_feedback f "
                        f"WHERE f.trace_id = memory_recall_traces.trace_id"
                        f")",
                        trace_ids,
                    )
                    deleted += max(0, int(cursor.rowcount or 0))
            if vacuum:
                connection.isolation_level = None
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                connection.execute("VACUUM")
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            elif deleted > 0:
                mode_row = connection.execute("PRAGMA auto_vacuum").fetchone()
                if mode_row and int(mode_row[0]) == 2:
                    connection.execute("PRAGMA incremental_vacuum(500)")
        return deleted

    def compact_existing_traces(
        self,
        *,
        keep_days: int | None = None,
        switch_incremental: bool = True,
        run_vacuum: bool = True,
        max_eliminated_details: int | None = None,
    ) -> dict[str, Any]:
        """Backfill turn links, prune old traces, compact surviving payloads, and reclaim space."""
        from .trace_candidates import compact_eliminated_candidate, has_eliminated_overflow, _resolve_detail_limit

        def _total_bytes() -> int:
            total = self.db_path.stat().st_size if self.db_path.exists() else 0
            wal = Path(f"{self.db_path}-wal")
            if wal.exists():
                total += wal.stat().st_size
            return total

        before_bytes = _total_bytes()
        pruned_traces = self.prune_old_traces(keep_days=keep_days, vacuum=False)
        detail_limit = _resolve_detail_limit(max_eliminated_details)
        rewritten_traces = 0

        with closing(self._connect()) as connection:
            trace_ids = [
                str(r["trace_id"])
                for r in connection.execute(
                    "SELECT trace_id FROM memory_recall_traces ORDER BY rowid ASC"
                ).fetchall()
            ]
            for offset in range(0, len(trace_ids), 200):
                batch_ids = trace_ids[offset : offset + 200]
                placeholders = ",".join("?" for _ in batch_ids)
                with connection:
                    rows = connection.execute(
                        f"SELECT trace_id, candidates_json, actual_sections_json, actual_injected_text "
                        f"FROM memory_recall_traces WHERE trace_id IN ({placeholders})",
                        batch_ids,
                    ).fetchall()
                    detail_rows = connection.execute(
                        f"SELECT trace_id, rank, candidate_json "
                        f"FROM memory_recall_candidate_details WHERE trace_id IN ({placeholders})",
                        batch_ids,
                    ).fetchall()
                    details_by_trace: dict[str, dict[int, dict[str, Any]]] = {}
                    for drow in detail_rows:
                        parsed_detail = _decode_json(drow["candidate_json"], None)
                        if isinstance(parsed_detail, dict):
                            details_by_trace.setdefault(str(drow["trace_id"]), {})[int(drow["rank"])] = parsed_detail

                    for row in rows:
                        tid = str(row["trace_id"])
                        raw_cands = _decode_json(row["candidates_json"], [])
                        existing_details = details_by_trace.get(tid, {})
                        new_cands: list[dict[str, Any]] = []
                        desired_details: dict[int, dict[str, Any]] = {}
                        for idx, cand in enumerate(raw_cands):
                            if not isinstance(cand, dict):
                                continue
                            if cand.get("decision") != "eliminated":
                                new_cands.append(cand)
                                continue
                            rank = int(cand.get("rank", idx + 1))
                            full_row = existing_details.get(rank) or cand
                            keep_detail = (
                                len(desired_details) < detail_limit
                                and has_eliminated_overflow(full_row)
                            )
                            if keep_detail:
                                desired_details[rank] = full_row
                            new_cands.append(
                                compact_eliminated_candidate(
                                    full_row,
                                    rank=rank,
                                    detail_available=keep_detail,
                                )
                            )

                        new_cands_json = _json_text(new_cands, max_chars=None)
                        sections_obj = _decode_json(row["actual_sections_json"], [])
                        new_injected = _compact_injected_text(
                            str(row["actual_injected_text"] or ""),
                            sections_obj if isinstance(sections_obj, list) else (),
                        )
                        details_changed = set(desired_details.keys()) != set(existing_details.keys())
                        row_changed = (
                            new_cands_json != row["candidates_json"]
                            or new_injected != row["actual_injected_text"]
                        )
                        if row_changed:
                            connection.execute(
                                "UPDATE memory_recall_traces "
                                "SET candidates_json = ?, actual_injected_text = ? "
                                "WHERE trace_id = ?",
                                (new_cands_json, new_injected, tid),
                            )
                        if details_changed:
                            to_delete = [
                                (tid, rank)
                                for rank in existing_details
                                if rank not in desired_details
                            ]
                            if to_delete:
                                connection.executemany(
                                    "DELETE FROM memory_recall_candidate_details WHERE trace_id = ? AND rank = ?",
                                    to_delete,
                                )
                            to_insert = [
                                (tid, rank, _json_text(detail, max_chars=None))
                                for rank, detail in desired_details.items()
                                if rank not in existing_details
                            ]
                            if to_insert:
                                connection.executemany(
                                    "INSERT OR REPLACE INTO memory_recall_candidate_details "
                                    "(trace_id, rank, candidate_json) VALUES (?, ?, ?)",
                                    to_insert,
                                )
                        if row_changed or details_changed:
                            rewritten_traces += 1

            integrity_ok = True
            if run_vacuum:
                connection.isolation_level = None
                if switch_incremental:
                    mode_row = connection.execute("PRAGMA auto_vacuum").fetchone()
                    if not mode_row or int(mode_row[0]) != 2:
                        connection.execute("PRAGMA auto_vacuum = INCREMENTAL")
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                connection.execute("VACUUM")
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            chk = connection.execute("PRAGMA integrity_check").fetchone()
            integrity_ok = bool(chk and str(chk[0]).casefold() == "ok")
            remaining_traces = int(connection.execute("SELECT COUNT(*) FROM memory_recall_traces").fetchone()[0])
            remaining_details = int(connection.execute("SELECT COUNT(*) FROM memory_recall_candidate_details").fetchone()[0])
            turn_links_count = int(connection.execute("SELECT COUNT(*) FROM memory_recall_turn_links").fetchone()[0])

        after_bytes = _total_bytes()
        return {
            "before_bytes": before_bytes,
            "after_bytes": after_bytes,
            "pruned_traces": pruned_traces,
            "rewritten_traces": rewritten_traces,
            "remaining_traces": remaining_traces,
            "remaining_details": remaining_details,
            "turn_links_count": turn_links_count,
            "integrity_ok": integrity_ok,
        }

    def create_trace(
        self,
        *,
        query_text: str,
        status: str,
        reference_date: str = "",
        session_id: str = "",
        user_message_id: str = "",
        mode: str = "shadow",
        metrics: Mapping[str, Any] | None = None,
        routing: Mapping[str, Any] | None = None,
        candidates: Sequence[Mapping[str, Any]] = (),
        evidence: Mapping[str, Any] | None = None,
        expected_projection_text: str = "",
        pipeline_version: str = TRACE_PIPELINE_VERSION,
        index_version: str = TRACE_INDEX_VERSION,
        projection_version: str = TRACE_PROJECTION_VERSION,
    ) -> str:
        from .trace_candidates import split_candidate_details

        self._maybe_prune_old_traces()
        bounded_candidates = self._bound_candidates(candidates)
        # These are already bounded by recall's candidate/projection policies.
        # A diagnostic display budget must not discard the adopted material.
        candidate_rows, details = split_candidate_details(
            _redact(bounded_candidates), max_chars=_MAX_JSON_CHARS)
        trace_id = uuid.uuid4().hex
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "INSERT INTO memory_recall_traces ("
                "trace_id, created_at, session_id, user_message_id, "
                "reference_date, mode, status, query_digest, pipeline_version, "
                "index_version, projection_version, metrics_json, routing_json, candidates_json, "
                "evidence_json, expected_projection_text"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    trace_id,
                    _utc_now(),
                    str(session_id or ""),
                    str(user_message_id or ""),
                    str(reference_date or ""),
                    str(mode or "shadow"),
                    str(status or "error"),
                    query_digest(query_text),
                    str(pipeline_version or TRACE_PIPELINE_VERSION),
                    str(index_version or TRACE_INDEX_VERSION),
                    str(projection_version or TRACE_PROJECTION_VERSION),
                    _json_text(metrics or {}),
                    _json_text(routing or {}),
                    _json_text(candidate_rows, max_chars=None),
                    _json_text(evidence or {}, max_chars=None),
                    str(_redact(expected_projection_text or "")),
                ),
            )
            connection.executemany(
                "INSERT INTO memory_recall_candidate_details (trace_id, rank, candidate_json) VALUES (?, ?, ?)",
                ((trace_id, rank, _json_text(detail, max_chars=None)) for rank, detail in details),
            )
        return trace_id

    @staticmethod
    def _finalized_payload_matches(
        row: sqlite3.Row | Mapping[str, Any],
        sections_json: str,
        injected_text: str,
    ) -> bool:
        existing_sections = _decode_json(row["actual_sections_json"], [])
        existing_resolved = _resolve_injected_text(
            str(row["actual_injected_text"] or ""),
            existing_sections if isinstance(existing_sections, list) else (),
        )
        return (
            row["actual_sections_json"] == sections_json
            and existing_resolved == injected_text
        )

    def finalize_trace(
        self,
        trace_id: str,
        *,
        actual_sections: Sequence[Mapping[str, Any]],
        actual_injected_text: str,
    ) -> bool:
        if not trace_id:
            return False
        redacted_sections = _redact(list(actual_sections))
        sections_json = json.dumps(
            redacted_sections, ensure_ascii=False, separators=(",", ":"), default=str
        )
        sections_list = json.loads(sections_json) if redacted_sections else []
        injected_text = str(_redact(actual_injected_text or ""))
        stored_injected_text = _compact_injected_text(injected_text, sections_list)
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                "SELECT finalized_at, actual_sections_json, actual_injected_text "
                "FROM memory_recall_traces WHERE trace_id = ?",
                (trace_id,),
            ).fetchone()
            if row is None:
                return False
            if row["finalized_at"]:
                return self._finalized_payload_matches(row, sections_json, injected_text)
            cursor = connection.execute(
                "UPDATE memory_recall_traces SET finalized_at = ?, "
                "actual_sections_json = ?, actual_injected_text = ? "
                "WHERE trace_id = ? AND finalized_at = ''",
                (_utc_now(), sections_json, stored_injected_text, trace_id),
            )
            if int(cursor.rowcount or 0) > 0:
                return True
            latest = connection.execute(
                "SELECT finalized_at, actual_sections_json, actual_injected_text "
                "FROM memory_recall_traces WHERE trace_id = ?",
                (trace_id,),
            ).fetchone()
            if latest is None or not latest["finalized_at"]:
                return False
            return self._finalized_payload_matches(latest, sections_json, injected_text)

    def bind_assistant_message(self, trace_id: str, assistant_message_id: str) -> bool:
        clean_id = str(assistant_message_id or "").strip()
        if not trace_id or not clean_id:
            return False
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                "SELECT assistant_message_id, session_id, user_message_id "
                "FROM memory_recall_traces WHERE trace_id = ?",
                (trace_id,),
            ).fetchone()
            if row is None:
                return False
            now = _utc_now()
            existing = str(row["assistant_message_id"] or "")
            if existing:
                if existing != clean_id:
                    return False
                connection.execute(
                    "INSERT OR IGNORE INTO memory_recall_message_bindings "
                    "(trace_id, message_id, binding_kind, ordinal, created_at) "
                    "VALUES (?, ?, 'final', 0, ?)",
                    (trace_id, clean_id, now),
                )
                self._upsert_turn_link(
                    connection,
                    session_id=str(row["session_id"] or ""),
                    reply_message_id=clean_id,
                    user_message_id=str(row["user_message_id"] or ""),
                    binding_kind="final",
                    ordinal=0,
                    created_at=now,
                )
                return True
            connection.execute(
                "UPDATE memory_recall_traces SET assistant_message_id = ? "
                "WHERE trace_id = ? AND assistant_message_id = ''",
                (clean_id, trace_id),
            )
            connection.execute(
                "INSERT OR IGNORE INTO memory_recall_message_bindings "
                "(trace_id, message_id, binding_kind, ordinal, created_at) "
                "VALUES (?, ?, 'final', 0, ?)",
                (trace_id, clean_id, now),
            )
            self._upsert_turn_link(
                connection,
                session_id=str(row["session_id"] or ""),
                reply_message_id=clean_id,
                user_message_id=str(row["user_message_id"] or ""),
                binding_kind="final",
                ordinal=0,
                created_at=now,
            )
            return True

    def record_turn_links(
        self,
        *,
        user_message_id: str,
        session_id: str = "",
        assistant_message_ids: Sequence[str] = (),
        final_assistant_message_id: str = "",
    ) -> int:
        """Persist durable user-reply turn links even without an active recall trace."""
        clean_user = str(user_message_id or "").strip()
        clean_ids = tuple(
            dict.fromkeys(
                value
                for item in assistant_message_ids
                if (value := str(item or "").strip())
            )
        )
        if not clean_user or not clean_ids:
            return 0
        clean_session = str(session_id or "").strip()
        clean_final = str(final_assistant_message_id or "").strip()
        now = _utc_now()
        with closing(self._connect()) as connection, connection:
            for ordinal, message_id in enumerate(clean_ids, start=1):
                kind = "final" if message_id == clean_final else "intermediate"
                self._upsert_turn_link(
                    connection,
                    session_id=clean_session,
                    reply_message_id=message_id,
                    user_message_id=clean_user,
                    binding_kind=kind,
                    ordinal=ordinal,
                    created_at=now,
                )
        return len(clean_ids)

    def bind_turn_messages_by_user(
        self,
        *,
        user_message_id: str,
        session_id: str = "",
        assistant_message_ids: Sequence[str] = (),
        final_assistant_message_id: str = "",
    ) -> bool:
        """Bind every persisted K bubble in one turn to the same trace."""

        clean_user = str(user_message_id or "").strip()
        clean_ids = tuple(
            dict.fromkeys(
                value
                for item in assistant_message_ids
                if (value := str(item or "").strip())
            )
        )
        clean_final = str(final_assistant_message_id or "").strip()
        if not clean_user or not clean_ids:
            return False
        clean_session = str(session_id or "").strip()
        with closing(self._connect()) as connection, connection:
            params: list[str] = [clean_user]
            where = "user_message_id = ?"
            if clean_session:
                where += " AND session_id = ?"
                params.append(clean_session)
            row = connection.execute(
                f"SELECT trace_id, assistant_message_id, session_id FROM memory_recall_traces "
                f"WHERE {where} ORDER BY created_at DESC LIMIT 1",
                params,
            ).fetchone()
            now = _utc_now()
            trace_session = (str(row["session_id"] or "") if row is not None else "") or clean_session
            for ordinal, message_id in enumerate(clean_ids, start=1):
                kind = "final" if message_id == clean_final else "intermediate"
                self._upsert_turn_link(
                    connection,
                    session_id=trace_session,
                    reply_message_id=message_id,
                    user_message_id=clean_user,
                    binding_kind=kind,
                    ordinal=ordinal,
                    created_at=now,
                )
            if row is None:
                return False
            trace_id = str(row["trace_id"])
            if clean_final:
                existing = str(row["assistant_message_id"] or "")
                if existing and existing != clean_final:
                    return False
                if not existing:
                    connection.execute(
                        "UPDATE memory_recall_traces SET assistant_message_id = ? "
                        "WHERE trace_id = ? AND assistant_message_id = ''",
                        (clean_final, trace_id),
                    )
            for ordinal, message_id in enumerate(clean_ids, start=1):
                kind = "final" if message_id == clean_final else "intermediate"
                connection.execute(
                    "INSERT OR IGNORE INTO memory_recall_message_bindings "
                    "(trace_id, message_id, binding_kind, ordinal, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        trace_id,
                        message_id,
                        kind,
                        ordinal,
                        now,
                    ),
                )
            return True

    def append_search_attempt_by_user_message(
        self,
        *,
        user_message_id: str,
        query_text: str,
        include_source_detail: bool,
        requested_limit: int,
        reused: bool,
        status: str,
        metrics: Mapping[str, Any] | None = None,
        projection_text: str = "",
        session_id: str = "",
    ) -> dict[str, Any] | None:
        clean_user = str(user_message_id or "").strip()
        if not clean_user:
            return None
        attempt_id = uuid.uuid4().hex
        created_at = _utc_now()
        bounded_projection = str(_redact(projection_text or ""))[:12_000]
        with closing(self._connect()) as connection, connection:
            params: list[str] = [clean_user]
            where = "user_message_id = ?"
            if str(session_id or "").strip():
                where += " AND session_id = ?"
                params.append(str(session_id).strip())
            trace = connection.execute(
                f"SELECT trace_id FROM memory_recall_traces WHERE {where} "
                "ORDER BY created_at DESC LIMIT 1",
                params,
            ).fetchone()
            if trace is None:
                return None
            trace_id = str(trace["trace_id"])
            ordinal = int(
                connection.execute(
                    "SELECT COALESCE(MAX(ordinal), 0) + 1 AS next_ordinal "
                    "FROM memory_recall_search_attempts WHERE trace_id = ?",
                    (trace_id,),
                ).fetchone()["next_ordinal"]
            )
            connection.execute(
                "INSERT INTO memory_recall_search_attempts "
                "(attempt_id, trace_id, ordinal, created_at, query_digest, "
                "include_source_detail, requested_limit, reused, status, "
                "metrics_json, projection_text) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    attempt_id,
                    trace_id,
                    ordinal,
                    created_at,
                    query_digest(query_text),
                    int(bool(include_source_detail)),
                    max(1, min(int(requested_limit), 10)),
                    int(bool(reused)),
                    str(status or "error"),
                    _json_text(metrics or {}),
                    bounded_projection,
                ),
            )
        return {
            "attempt_id": attempt_id,
            "trace_id": trace_id,
            "ordinal": ordinal,
            "created_at": created_at,
            "include_source_detail": bool(include_source_detail),
            "requested_limit": max(1, min(int(requested_limit), 10)),
            "reused": bool(reused),
            "status": str(status or "error"),
        }

    def append_feedback(self, trace_id: str, label: str, note: str = "") -> dict[str, Any] | None:
        clean_label = str(label or "").strip()
        if clean_label not in TRACE_FEEDBACK_LABELS:
            raise ValueError("unsupported memory recall feedback label")
        clean_note = str(_redact(str(note or "").strip()))
        if len(clean_note) > _MAX_NOTE_CHARS:
            raise ValueError("memory recall feedback note is too long")
        feedback_id = uuid.uuid4().hex
        created_at = _utc_now()
        with closing(self._connect()) as connection, connection:
            exists = connection.execute(
                "SELECT 1 FROM memory_recall_traces WHERE trace_id = ?", (trace_id,)
            ).fetchone()
            if exists is None:
                return None
            connection.execute(
                "INSERT INTO memory_recall_feedback "
                "(feedback_id, trace_id, label, note, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (feedback_id, trace_id, clean_label, clean_note, created_at),
            )
        return {
            "feedback_id": feedback_id,
            "trace_id": trace_id,
            "label": clean_label,
            "note": clean_note,
            "created_at": created_at,
        }

    def get_by_assistant_message(self, assistant_message_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                "SELECT DISTINCT t.* FROM memory_recall_traces AS t "
                "LEFT JOIN memory_recall_message_bindings AS b ON b.trace_id = t.trace_id "
                "WHERE t.assistant_message_id = ? OR b.message_id = ? "
                "ORDER BY t.created_at DESC LIMIT 1",
                (str(assistant_message_id or ""), str(assistant_message_id or "")),
            ).fetchone()
            if row is None:
                return None
            feedback_rows = connection.execute(
                "SELECT feedback_id, label, note, created_at "
                "FROM memory_recall_feedback WHERE trace_id = ? "
                "ORDER BY created_at ASC, feedback_id ASC",
                (row["trace_id"],),
            ).fetchall()
            search_rows = self._search_rows(connection, str(row["trace_id"]))
            binding_rows = self._binding_rows(connection, str(row["trace_id"]))
        return self._public_row(row, feedback_rows, search_rows, binding_rows)

    def get_candidate_detail(self, trace_id: str, rank: int) -> dict[str, Any] | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT candidate_json FROM memory_recall_candidate_details WHERE trace_id=? AND rank=?",
                (str(trace_id), int(rank)),
            ).fetchone()
        return _decode_json(row['candidate_json'], None) if row else None

    def get_by_trace_id(self, trace_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                "SELECT * FROM memory_recall_traces WHERE trace_id = ?", (trace_id,)
            ).fetchone()
            if row is None:
                return None
            feedback_rows = connection.execute(
                "SELECT feedback_id, label, note, created_at "
                "FROM memory_recall_feedback WHERE trace_id = ? "
                "ORDER BY created_at ASC, feedback_id ASC",
                (trace_id,),
            ).fetchall()
            search_rows = self._search_rows(connection, trace_id)
            binding_rows = self._binding_rows(connection, trace_id)
        return self._public_row(row, feedback_rows, search_rows, binding_rows)

    def delete_by_message_ids(self, message_ids: Sequence[str]) -> int:
        clean_ids = tuple(
            dict.fromkeys(
                clean
                for item in message_ids
                if (clean := str(item or "").strip())
            )
        )
        if not clean_ids:
            return 0
        placeholders = ",".join("?" for _ in clean_ids)
        with closing(self._connect()) as connection, connection:
            bound_rows = connection.execute(
                f"SELECT DISTINCT trace_id FROM memory_recall_message_bindings "
                f"WHERE message_id IN ({placeholders})",
                clean_ids,
            ).fetchall()
            bound_trace_ids = tuple(str(row["trace_id"]) for row in bound_rows)
            binding_clause = ""
            params: tuple[str, ...] = (*clean_ids, *clean_ids)
            if bound_trace_ids:
                trace_placeholders = ",".join("?" for _ in bound_trace_ids)
                binding_clause = f" OR trace_id IN ({trace_placeholders})"
                params = (*params, *bound_trace_ids)
            victim_rows = connection.execute(
                f"SELECT trace_id, session_id, user_message_id, assistant_message_id "
                f"FROM memory_recall_traces WHERE "
                f"assistant_message_id IN ({placeholders}) OR "
                f"user_message_id IN ({placeholders}){binding_clause}",
                params,
            ).fetchall()
            victim_trace_ids = tuple(str(row["trace_id"]) for row in victim_rows)
            connection.execute(
                f"DELETE FROM memory_recall_turn_links WHERE "
                f"reply_message_id IN ({placeholders}) OR user_message_id IN ({placeholders})",
                (*clean_ids, *clean_ids),
            )
            if victim_trace_ids:
                vt_placeholders = ",".join("?" for _ in victim_trace_ids)
                victim_replies = connection.execute(
                    f"SELECT COALESCE(t.session_id, ''), b.message_id, COALESCE(t.user_message_id, '') "
                    f"FROM memory_recall_message_bindings AS b "
                    f"JOIN memory_recall_traces AS t ON t.trace_id = b.trace_id "
                    f"WHERE b.trace_id IN ({vt_placeholders})",
                    victim_trace_ids,
                ).fetchall()
                for vr in victim_replies:
                    connection.execute(
                        "DELETE FROM memory_recall_turn_links WHERE session_id = ? AND reply_message_id = ? AND user_message_id = ?",
                        (str(vr[0] or ""), str(vr[1] or ""), str(vr[2] or "")),
                    )
                for vr in victim_rows:
                    if vr["assistant_message_id"] and vr["user_message_id"]:
                        connection.execute(
                            "DELETE FROM memory_recall_turn_links WHERE session_id = ? AND reply_message_id = ? AND user_message_id = ?",
                            (str(vr["session_id"] or ""), str(vr["assistant_message_id"]), str(vr["user_message_id"])),
                        )
            cursor = connection.execute(
                f"DELETE FROM memory_recall_traces WHERE "
                f"assistant_message_id IN ({placeholders}) OR "
                f"user_message_id IN ({placeholders}){binding_clause}",
                params,
            )
            return max(0, int(cursor.rowcount or 0))

    @staticmethod
    def _search_rows(connection: sqlite3.Connection, trace_id: str) -> list[sqlite3.Row]:
        return connection.execute(
            "SELECT attempt_id, ordinal, created_at, query_digest, "
            "include_source_detail, requested_limit, reused, status, "
            "metrics_json, projection_text FROM memory_recall_search_attempts "
            "WHERE trace_id = ? ORDER BY ordinal ASC",
            (trace_id,),
        ).fetchall()

    @staticmethod
    def _binding_rows(connection: sqlite3.Connection, trace_id: str) -> list[sqlite3.Row]:
        return connection.execute(
            "SELECT message_id, binding_kind, ordinal FROM memory_recall_message_bindings "
            "WHERE trace_id = ? ORDER BY ordinal ASC, message_id ASC",
            (trace_id,),
        ).fetchall()

    @staticmethod
    def _public_row(
        row: sqlite3.Row,
        feedback_rows: Sequence[sqlite3.Row],
        search_rows: Sequence[sqlite3.Row] = (),
        binding_rows: Sequence[sqlite3.Row] = (),
    ) -> dict[str, Any]:
        candidates = _decode_json(row["candidates_json"], [])
        actual_sections = _decode_json(row["actual_sections_json"], [])
        resolved_injected = _resolve_injected_text(
            str(row["actual_injected_text"] or ""),
            actual_sections if isinstance(actual_sections, list) else (),
        )
        return {
            "trace_id": row["trace_id"],
            "created_at": row["created_at"],
            "finalized_at": row["finalized_at"],
            "session_id": row["session_id"],
            "user_message_id": row["user_message_id"],
            "assistant_message_id": row["assistant_message_id"],
            "reference_date": row["reference_date"],
            "mode": row["mode"],
            "status": row["status"],
            "query_digest": row["query_digest"],
            "pipeline_version": row["pipeline_version"],
            "index_version": row["index_version"],
            "projection_version": row["projection_version"],
            "metrics": _decode_json(row["metrics_json"], {}),
            "routing": _decode_json(row["routing_json"], {}),
            "candidates": candidates,
            "candidate_details_deferred": sum(bool(item.get('detail_available')) for item in candidates),
            "evidence": _decode_json(row["evidence_json"], {}),
            "expected_projection_text": row["expected_projection_text"],
            "actual_sections": actual_sections,
            "actual_injected_text": resolved_injected,
            "feedback": [dict(item) for item in feedback_rows],
            "active_searches": [
                {
                    "attempt_id": item["attempt_id"],
                    "ordinal": item["ordinal"],
                    "created_at": item["created_at"],
                    "query_digest": item["query_digest"],
                    "include_source_detail": bool(item["include_source_detail"]),
                    "requested_limit": item["requested_limit"],
                    "reused": bool(item["reused"]),
                    "status": item["status"],
                    "metrics": _decode_json(item["metrics_json"], {}),
                    "projection_text": item["projection_text"],
                }
                for item in search_rows
            ],
            "message_bindings": [dict(item) for item in binding_rows],
        }


def collect_memory_sections(
    sections: Mapping[str, Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], str]:
    """Extract exact memory-only Builder sections in their existing order."""

    collected: list[dict[str, Any]] = []
    text_blocks: list[str] = []
    skipped_statuses = {
        "disabled",
        "gated",
        "empty",
        "error",
        "shadow_observed",
        "shadow_preview",
        "not_observed",
        "not_configured",
        "no_query",
        "warming",
    }
    for name, raw in sections.items():
        if name not in MEMORY_SECTION_NAMES or not isinstance(raw, Mapping):
            continue
        status = str(raw.get("status") or "")
        text = str(raw.get("text") or "")
        if status in skipped_statuses or not text.strip():
            continue
        item = {
            "name": name,
            "status": status or "ok",
            "text": text,
            "chars": len(text),
            "tokens": int(raw.get("tokens") or 0),
        }
        collected.append(item)
        text_blocks.append(f"[{name}]\n{text}")
    return collected, "\n\n".join(text_blocks)


__all__ = [
    "MEMORY_SECTION_NAMES",
    "MemoryRecallTraceStore",
    "TRACE_FEEDBACK_LABELS",
    "TRACE_INDEX_VERSION",
    "TRACE_PIPELINE_VERSION",
    "TRACE_PROJECTION_VERSION",
    "collect_memory_sections",
    "default_trace_db_path",
    "get_default_trace_store",
    "query_digest",
    "trace_enabled",
]
