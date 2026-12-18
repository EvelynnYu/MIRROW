"""Rebuildable pending encoding cache, not a second event authority."""
from __future__ import annotations

import json
import hashlib
import sqlite3
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path

from .encoding import ParsedEncoding
from .models import BatchSourceRef, EventDraft, SourceRef


def cache_path(source):
    return Path(source.db_path).parent / "scene_digests.db"


def _decode_encoding(payload):
    if payload.get('source_updates') or payload.get('overflow'):
        raise ValueError('scene_encoding_incomplete')
    events = tuple(EventDraft(**{**item, 'sources': tuple(SourceRef(**ref)
                   for ref in item['sources'])}) for item in payload['events'])
    return ParsedEncoding(**{**payload, 'events': events})


class SceneDigestStore:
    def __init__(self, path, *, create=False):
        self.path = Path(path).resolve()
        if create:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path)) as db, db:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS scene_encodings (
                        batch_id TEXT PRIMARY KEY, source_digest TEXT NOT NULL,
                        sources TEXT NOT NULL, context_sources TEXT NOT NULL,
                        events TEXT NOT NULL, report TEXT NOT NULL,
                        box_id TEXT NOT NULL, active_date TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS scene_attempts (
                        batch_id TEXT PRIMARY KEY, source_digest TEXT NOT NULL,
                        attempts INTEGER NOT NULL, retry_at REAL NOT NULL);
                    CREATE TABLE IF NOT EXISTS day_scene_groups (
                        active_date TEXT PRIMARY KEY, settlement_id TEXT NOT NULL,
                        source_digest TEXT NOT NULL, sources TEXT NOT NULL, items TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS half_day_notes (
                        active_date TEXT NOT NULL, period INTEGER NOT NULL, source_digest TEXT NOT NULL,
                        source_count INTEGER NOT NULL,
                        status TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '', usage TEXT NOT NULL DEFAULT '{}',
                        PRIMARY KEY(active_date, period));
                """)
                self._ensure_half_day_chunks(db)

    def half_day_notes(self, day):
        if not self.path.is_file():
            return {}
        with closing(sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='half_day_notes'").fetchone():
                return {}
            return {period: (digest, status, summary, count) for period, digest, status, summary, count in db.execute(
                'SELECT period,source_digest,status,summary,source_count FROM half_day_notes WHERE active_date=?', (day,))}

    def half_day_note_was_truncated(self, day, period):
        """Older notes retained usage but only the call ledger recorded the finish reason."""
        audit = self.path.with_name('api_calls.db')
        if not audit.is_file():
            return False
        try:
            with closing(sqlite3.connect(audit.as_uri() + '?mode=ro', uri=True)) as db:
                result = db.execute(
                    "SELECT finish_reason FROM attempts WHERE task_id=? ORDER BY started_at DESC LIMIT 1",
                    (f'memory_half_day_{day}_{period}',)).fetchone()
            return bool(result and result[0] in ('length', 'MAX_TOKENS', 'max_output_tokens'))
        except sqlite3.OperationalError:
            return False

    def claim_half_day(self, day, period, digest, count):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute("INSERT OR IGNORE INTO half_day_notes(active_date,period,source_digest,source_count,status) "
                              "VALUES(?,?,?,?,'started')", (day, period, digest, count)).rowcount == 1

    def finish_half_day(self, day, period, digest, status, summary, usage):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE half_day_notes SET status=?,summary=?,usage=? WHERE active_date=? "
                       "AND period=? AND source_digest=? AND status='started'",
                       (status, summary, json.dumps(usage), day, period, digest))

    def release_half_day(self, day, period, digest, status):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE half_day_notes SET status=? WHERE active_date=? AND period=? "
                       "AND source_digest=? AND status='awaiting_idle'", (status, day, period, digest))

    def half_day_chunks(self, day, period):
        """Extra source-disjoint notes after the original half-day note."""
        if not self.path.is_file():
            return []
        with closing(sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='half_day_note_chunks'").fetchone():
                return []
            return list(db.execute(
                'SELECT source_start,source_digest,status,summary,source_count,recovery '
                'FROM half_day_note_chunks WHERE active_date=? AND period=? ORDER BY source_start',
                (day, period)))

    @staticmethod
    def _ensure_half_day_chunks(db):
        db.execute("""CREATE TABLE IF NOT EXISTS half_day_note_chunks (
            active_date TEXT NOT NULL, period INTEGER NOT NULL,
            source_start INTEGER NOT NULL, source_digest TEXT NOT NULL,
            source_count INTEGER NOT NULL, status TEXT NOT NULL,
            summary TEXT NOT NULL DEFAULT '', usage TEXT NOT NULL DEFAULT '{}',
            recovery INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(active_date, period, source_start, recovery))""")

    def claim_half_day_chunk(self, day, period, start, digest, count, *, recovery=False):
        """Claim one immutable source span. Completed and failed spans do not retry."""
        with closing(sqlite3.connect(self.path)) as db, db:
            self._ensure_half_day_chunks(db)
            return db.execute(
                "INSERT OR IGNORE INTO half_day_note_chunks("
                "active_date,period,source_start,source_digest,source_count,status,recovery) "
                "VALUES(?,?,?,?,?, 'started', ?)",
                (day, period, start, digest, count, int(recovery))).rowcount == 1

    def finish_half_day_chunk(self, day, period, start, digest, status, summary, usage):
        with closing(sqlite3.connect(self.path)) as db, db:
            self._ensure_half_day_chunks(db)
            db.execute(
                "UPDATE half_day_note_chunks SET status=?,summary=?,usage=? WHERE "
                "active_date=? AND period=? AND source_start=? AND source_digest=? AND status='started'",
                (status, summary, json.dumps(usage), day, period, start, digest))

    def release_half_day_chunk(self, day, period, start, digest, status):
        with closing(sqlite3.connect(self.path)) as db, db:
            self._ensure_half_day_chunks(db)
            db.execute(
                "UPDATE half_day_note_chunks SET status=? WHERE active_date=? AND period=? "
                "AND source_start=? AND source_digest=? AND status='awaiting_idle'",
                (status, day, period, start, digest))

    def load(self, plan, source):
        try:
            return self._load(plan, source)
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
            # A corrupt rebuildable cache cannot block canonical day ingestion.
            return None

    def _load(self, plan, source):
        if not self.path.is_file():
            return None
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT * FROM scene_encodings WHERE batch_id=?", (plan.batch.batch_id,)).fetchone()
        if not row or row["source_digest"] != plan.batch.source_digest:
            return None
        refs = tuple(BatchSourceRef(**item) for item in json.loads(row["sources"]))
        context = tuple(BatchSourceRef(**item) for item in json.loads(row["context_sources"]))
        if refs != plan.batch_sources or not source.validate_batch(plan.batch, batch_sources=refs):
            return None
        if context and not source.validate_batch_sources(context):
            return None
        payload = json.loads(row["events"])
        parsed = _decode_encoding(payload)
        if parsed.events and not source.validate_refs(tuple(ref for event in parsed.events for ref in event.sources)):
            return None
        return parsed

    def frozen_box(self, box, source):
        """Read a daytime draft, retaining its original body fingerprints.

        Text edits may change technical batch sizes, so compare the whole box
        membership. Deletions, moves and reopening still invalidate the draft.
        This result is never accepted by the strict formal-commit load path.
        """
        if not box.closed or not self.path.is_file():
            return None
        current = tuple(ref for batch in box.batches for ref in batch.batch_sources)
        if not current:
            return None
        identity = lambda ref: replace(ref, content_digest='', raw_digest='')
        by_id = {ref.message_id: i for i, ref in enumerate(current)}
        try:
            with closing(sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True)) as db:
                rows = db.execute('SELECT sources,context_sources,events,report FROM scene_encodings '
                                  'WHERE box_id=? AND active_date=? ORDER BY rowid DESC',
                                  (box.box_id, box.active_date)).fetchall()
            selected, used = [], set()
            from .formal_box_policy import DRAFT_VERSION
            expected_formal = all(plan.batch.prompt_version == DRAFT_VERSION for plan in box.batches)
            for raw_refs, raw_context, raw_events, raw_report in rows:
                if (json.loads(raw_report).get('contract_version') == DRAFT_VERSION) != expected_formal:
                    continue
                refs = tuple(BatchSourceRef(**item) for item in json.loads(raw_refs))
                positions = [by_id.get(ref.message_id, -1) for ref in refs]
                if (not positions or min(positions) < 0 or
                        positions != list(range(positions[0], positions[0] + len(refs))) or
                        any(identity(ref) != identity(current[i]) for ref, i in zip(refs, positions))):
                    continue
                if used.intersection(positions):
                    continue
                context = tuple(BatchSourceRef(**item) for item in json.loads(raw_context))
                context_now = {row.message_id: row.as_batch_source_ref() for row in
                               source.read_message_ids(tuple(ref.message_id for ref in context))} if context else {}
                if any(ref.message_id not in context_now or
                       identity(ref) != identity(context_now[ref.message_id]) for ref in context):
                    continue
                parsed = _decode_encoding(json.loads(raw_events))
                allowed = {ref.message_id for ref in refs}
                if any(ref.message_id not in allowed for event in parsed.events for ref in event.sources):
                    continue
                edited_context = tuple(ref.message_id for ref in context
                                       if ref != context_now[ref.message_id])
                selected.append((positions[0], refs, parsed, edited_context))
                used.update(positions)
            if used != set(range(len(current))) or not source.validate_batch_sources(current):
                return None
            selected.sort(key=lambda item: item[0])
            frozen = tuple(ref for _, refs, _, _ in selected for ref in refs)
            return {'encodings': tuple(parsed for _, _, parsed, _ in selected),
                    'sources': frozen,
                    'edited_message_ids': tuple(old.message_id for old, new in zip(frozen, current)
                                                if old != new),
                    'context_edited_message_ids': tuple(dict.fromkeys(
                        mid for _, _, _, edited in selected for mid in edited))}
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
            return None

    def save(self, box, plan, parsed, report, source, *, context_sources=()):
        if not box.closed or not source.validate_batch(plan.batch, batch_sources=plan.batch_sources):
            raise ValueError("scene_sources_changed")
        if context_sources and not source.validate_batch_sources(context_sources):
            raise ValueError("scene_context_changed")
        if parsed.overflow or parsed.source_updates:
            raise ValueError("scene_encoding_incomplete")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR REPLACE INTO scene_encodings VALUES(?,?,?,?,?,?,?,?)", (
                plan.batch.batch_id, plan.batch.source_digest,
                json.dumps([asdict(ref) for ref in plan.batch_sources]),
                json.dumps([asdict(ref) for ref in context_sources]),
                json.dumps(asdict(parsed), ensure_ascii=False),
                json.dumps(report), box.box_id, box.active_date,
            ))

    def claim(self, plan, *, now, context_sources=()):
        from .models import batch_source_payload
        context_digest = hashlib.sha256(json.dumps([batch_source_payload(ref) for ref in context_sources], sort_keys=True).encode()).hexdigest()
        revision = plan.batch.source_digest + ":" + context_digest
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT source_digest,attempts,retry_at FROM scene_attempts WHERE batch_id=?",
                             (plan.batch.batch_id,)).fetchone()
            attempts = old[1] if old and old[0] == revision else 0
            if old and old[0] == revision and (attempts >= 3 or old[2] > now):
                return False
            db.execute("INSERT OR REPLACE INTO scene_attempts VALUES(?,?,?,?)",
                       (plan.batch.batch_id, revision, attempts + 1, now + 3600))
            return True

    def projection(self, planner, active_date, *, completed_before=""):
        """Only currently closed, completely encoded boxes can replace raw text."""
        items = []
        complete = True
        for box in planner.boxes_for_day(active_date, completed_before=completed_before):
            if not box.closed:
                complete = False
                continue
            encodings = [self.load(batch, planner.source) for batch in box.batches]
            if any(encoding is None for encoding in encodings):
                complete = False
                continue
            for batch, encoding in zip(box.batches, encodings):
                from .day_projection import render_k_facing_summary
                # Atomic summaries are provisional subscene impressions. The day
                # settlement is responsible for later semantic regrouping.
                from .state_changes import validated_changes, render
                current = {m.message_id: m for m in planner.source.read_batch(batch.batch_sources)}
                summaries = []
                changes_valid = True
                for event in encoding.events:
                    changes = event.attributes.get('state_changes', [])
                    valid = validated_changes(changes, current, {ref.message_id for ref in event.sources})
                    if len(valid) != len(changes):
                        changes_valid = False
                        break
                    # A valid progress field can contain the only preserved
                    # correction/outcome. Scene replacement must include it.
                    prose = '\n'.join(part for part in (render(valid), event.summary) if part)
                    summaries.append(render_k_facing_summary(prose))
                if not changes_valid:
                    complete = False
                    continue
                refs = batch.batch_sources
                items.append({"order": len(items), "box_id": box.box_id,
                              "summary": "；".join(summaries),
                              "message_ids": [ref.message_id for ref in refs],
                              "start_ts": refs[0].source_ts, "end_ts": refs[-1].source_ts,
                              "vividness": max((event.importance + abs(event.emotional_weight)
                                                for event in encoding.events), default=0.0),
                              "source_count": len(refs), "stage": "provisional"})
        return {"active_date": active_date, "items": items, "complete": complete}

    def save_scene_groups(self, active_date, settlement_id, refs, items, source):
        if not source.validate_batch_sources(refs):
            raise ValueError("scene_group_source_changed")
        from .models import digest_batch_sources
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR REPLACE INTO day_scene_groups VALUES(?,?,?,?,?)", (
                active_date, settlement_id, digest_batch_sources(refs),
                json.dumps([asdict(ref) for ref in refs]), json.dumps(items, ensure_ascii=False)))

    def load_scene_groups(self, active_date, settlement_id, refs, source):
        if not self.path.is_file() or not settlement_id:
            return None
        try:
            from .models import digest_batch_sources
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
                row = db.execute("SELECT settlement_id,source_digest,sources,items FROM day_scene_groups "
                                 "WHERE active_date=?", (active_date,)).fetchone()
            if not row or row[0] != settlement_id or row[1] != digest_batch_sources(refs):
                return None
            frozen = tuple(BatchSourceRef(**ref) for ref in json.loads(row[2]))
            if frozen != refs or not source.validate_batch_sources(frozen):
                return None
            items = json.loads(row[3])
            allowed = {ref.message_id for ref in refs}
            if (not isinstance(items, list) or not items or any(not isinstance(item, dict)
                or not isinstance(item.get("summary"), str) or not item.get("message_ids")
                or not set(item["message_ids"]).issubset(allowed) for item in items)):
                return None
            return items
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
            return None
