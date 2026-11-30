"""Read-only completion and drift checks against durable source manifests."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path

from .replay import ReplayDayPlan


@dataclass(frozen=True)
class DaySourceCoverage:
    source_changed: bool = False
    zero_event_complete: bool = False
    repaired_complete: bool = False
    manifest_complete: bool = False
    formal_boxes_complete: bool = False


def inspect_day_source_coverage(
    memory_db_path: str | Path, day: ReplayDayPlan, *,
    source_namespace: str, authority_digest: str,
) -> DaySourceCoverage:
    """Compare the latest promoted generation, never a union of old revisions.

    A repair receipt also proves completion when the repaired day has no rows
    or events. Ordinary zero-event completion is proven by all durable batch
    manifests exactly matching the current source, including content digests.
    """
    uri = Path(memory_db_path).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        has_receipts = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='day_repair_receipts'"
        ).fetchone() is not None
        receipt = connection.execute(
            'SELECT authority_digest FROM day_repair_receipts '
            'WHERE source_namespace=? AND active_date=? '
            'ORDER BY created_at DESC, rowid DESC LIMIT 1',
            (source_namespace, day.active_date),
        ).fetchone() if has_receipts else None
        if receipt is not None:
            changed = str(receipt['authority_digest']) != authority_digest
            from .repair_batches import latest_repair, INCREMENTAL_REPAIR_VERSION
            latest = latest_repair(connection, day.active_date, source_namespace)
            zero = False
            if not changed and latest['repair_contract_version'] == INCREMENTAL_REPAIR_VERSION:
                from .day_settlement_lineage import effective_event_status_sql
                zero = connection.execute('SELECT 1 FROM events e JOIN encoding_batches b ON b.id=e.batch_id '
                    'WHERE b.source_namespace=? AND b.active_date=? AND ' + effective_event_status_sql('e') +
                    "='active' LIMIT 1", (source_namespace, day.active_date)).fetchone() is None
            return DaySourceCoverage(source_changed=changed, repaired_complete=not changed,
                                     zero_event_complete=zero)
        batches = connection.execute(
            'SELECT id,status,event_count,prompt_version FROM encoding_batches '
            'WHERE source_namespace=? AND active_date=?',
            (source_namespace, day.active_date),
        ).fetchall()
        if not batches:
            return DaySourceCoverage()
        settled = connection.execute(
            'SELECT 1 FROM day_settlements WHERE source_namespace=? AND active_date=? LIMIT 1',
            (source_namespace, day.active_date),
        ).fetchone() is not None
        complete = all(row['status'] == 'completed' for row in batches)
        zero = complete and all(row['event_count'] == 0 for row in batches)
        from .formal_box_policy import FINAL_VERSION
        formal = any(row['prompt_version'] == FINAL_VERSION and row['status'] == 'completed' for row in batches)
        # An unfinished initial encode is allowed to resume its remaining
        # batches; its incomplete coverage alone is not a source mutation.
        if not settled and not zero and not formal:
            return DaySourceCoverage()
        rows = connection.execute(
            'SELECT s.* FROM encoding_batch_sources s JOIN encoding_batches b ON b.id=s.batch_id '
            'WHERE b.source_namespace=? AND b.active_date=? AND b.status=?',
            (source_namespace, day.active_date, 'completed'),
        ).fetchall()
        from .uncited_source_revision import load_reviews, reviewed_source
        reviews = load_reviews(connection, active_date=day.active_date)
        if reviews:
            rows = [reviewed_source(row, reviews) for row in rows]
    current = {ref.message_id: asdict(ref) for batch in day.batches for ref in batch.batch_sources}
    stored = {}
    for row in rows:
        values = dict(row)
        values.pop('batch_id')
        values.pop('source_order')
        values.setdefault('raw_digest', '')
        identifier = values['message_id']
        if identifier in stored and stored[identifier] != values:
            return DaySourceCoverage(source_changed=True)
        stored[identifier] = values
    changed = stored != current
    if formal and not settled:
        # Each formal batch commits a complete session, unlike old technical
        # prefixes. Another session may be pending; changes inside a committed
        # session (including a new tail) require versioned repair.
        committed_sessions = {ref['session_id'] for ref in stored.values()}
        committed_current = {mid: ref for mid, ref in current.items() if ref['session_id'] in committed_sessions}
        return DaySourceCoverage(source_changed=stored != committed_current,
                                 zero_event_complete=zero and not changed,
                                 formal_boxes_complete=complete and not changed)
    if zero and not settled and changed:
        # A zero-event prefix has no durable day-settlement receipt. It can
        # equally be an interrupted encode or a formerly empty day followed
        # by a new tail; both safely resume ingestion. A mutation/removal of
        # an encoded row, or insertion inside its range, needs a new version.
        from .formal_box_policy import for_day
        prefix = set(current) if for_day(day.active_date) else set(tuple(current)[:len(stored)])
        membership = set(stored).issubset(prefix) if for_day(day.active_date) else set(stored) == prefix
        if stored and membership and all(
            current[identifier] == values for identifier, values in stored.items()
        ):
            return DaySourceCoverage()
    return DaySourceCoverage(source_changed=changed, zero_event_complete=zero and not changed,
                             manifest_complete=complete and settled and not changed)
