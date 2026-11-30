"""Effective batch generations and exact reuse for a local source repair."""
from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3

INCREMENTAL_REPAIR_VERSION = 'day-repair-v2'


def latest_repair(connection, active_date, namespace='mainline'):
    if not connection.execute("SELECT 1 FROM sqlite_master WHERE name='day_repair_receipts'").fetchone():
        return None
    return connection.execute('SELECT * FROM day_repair_receipts WHERE source_namespace=? AND active_date=? '
        'ORDER BY created_at DESC,rowid DESC LIMIT 1', (namespace, active_date)).fetchone()


def effective_batch_ids(connection, active_date, namespace='mainline'):
    """A repair's complete membership includes retained and zero-event batches."""
    receipt = latest_repair(connection, active_date, namespace)
    if receipt and receipt['repair_contract_version'] == INCREMENTAL_REPAIR_VERSION:
        return tuple(row[0] for row in connection.execute(
            'SELECT batch_id FROM day_repair_batches WHERE repair_id=? ORDER BY batch_order', (receipt['id'],)))
    condition = ' AND encoder_version=?' if receipt else ''
    args = (namespace, active_date, receipt['repair_encoder_version']) if receipt else (namespace, active_date)
    return tuple(row[0] for row in connection.execute(
        "SELECT id FROM encoding_batches WHERE source_namespace=? AND active_date=? AND status='completed'" +
        condition + ' ORDER BY completed_at DESC,id', args))


def current_settlement_version(connection, active_date, namespace='mainline'):
    from .day_settlement import settlement_version_for_active_date
    receipt = latest_repair(connection, active_date, namespace)
    return (receipt['repair_settlement_version'] if receipt and
            receipt['repair_contract_version'] == INCREMENTAL_REPAIR_VERSION else
            settlement_version_for_active_date(active_date))


def current_settlement_clause(connection, alias='s'):
    """Retain old receipts as history, not work for the current generation."""
    if not connection.execute("SELECT 1 FROM sqlite_master WHERE name='day_repair_receipts'").fetchone():
        return '1=1'
    return (f"NOT EXISTS (SELECT 1 FROM day_repair_receipts r WHERE r.id=(SELECT id FROM day_repair_receipts "
            f"WHERE source_namespace={alias}.source_namespace AND active_date={alias}.active_date "
            f"ORDER BY created_at DESC,rowid DESC LIMIT 1) AND r.repair_contract_version='day-repair-v2' "
            f"AND {alias}.settlement_version<>r.repair_settlement_version)")


def reusable_batches(memory_db, source, day, *, namespace='mainline'):
    """Map current plan positions to unchanged, still-active original batches.

    Only the previous effective generation is eligible. Historical retracted
    outputs cannot become active again when edited text happens to change back.
    """
    from .store import MemoryV2Store
    store = MemoryV2Store(memory_db, initialise=False)
    result = {}
    with closing(sqlite3.connect(Path(memory_db).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        candidates = [db.execute('SELECT * FROM encoding_batches WHERE id=?', (bid,)).fetchone()
                      for bid in effective_batch_ids(db, day.active_date, namespace)]
        from .uncited_source_revision import load_reviews, reviewed_batch
        reviews = load_reviews(db, active_date=day.active_date)
        candidates = [reviewed_batch(row, reviews) for row in candidates]
        for index, current in enumerate(day.batches):
            for old in candidates:
                if (old['source_digest'] != current.batch.source_digest
                        or old['session_id'] != current.batch.session_id
                        or old['prompt_version'] != current.batch.prompt_version
                        or old['encoder_version'].split('+day-repair-', 1)[0] != current.batch.encoder_version):
                    continue
                batch = replace(current.batch, encoder_version=old['encoder_version'], batch_id=old['id'])
                events = db.execute('SELECT e.id,COALESCE((SELECT status FROM event_status_log s '
                    "WHERE s.event_id=e.id ORDER BY created_at DESC,id DESC LIMIT 1),'active') AS status "
                    'FROM events e WHERE batch_id=?', (old['id'],)).fetchall()
                if len(events) != old['event_count'] or any(e['status'] != 'active' for e in events):
                    continue
                cached = store.load_completed_events(batch, batch_sources=current.batch_sources,
                                                       batch_source_validator=source.validate_batch_sources)
                if cached is None or (cached and not source.validate_refs(tuple(ref for e in cached for ref in e.sources))):
                    continue
                result[index] = (replace(current, batch=batch, root_batch_id=old['id']),
                                 tuple(e['id'] for e in events))
                break
    return result


def effective_day(memory_db, source, day, *, namespace='mainline'):
    """Resolve a fully repaired day for settlement without encoding it again."""
    batches = reusable_batches(memory_db, source, day, namespace=namespace)
    if len(batches) != len(day.batches):
        raise ValueError('repaired_day_batch_coverage_incomplete')
    return replace(day, batches=tuple(batches[i][0] for i in range(len(day.batches))))
