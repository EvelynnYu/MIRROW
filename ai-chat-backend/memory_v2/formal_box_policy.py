"""One activation boundary; technical draft batches and formal storage differ."""
from dataclasses import replace
from datetime import date
import os

VERSION = 'formal-box-v1'
DRAFT_VERSION = VERSION + ':draft'
FINAL_VERSION = VERSION + ':day-owned-parts'


def start_date():
    value = os.environ.get('MIRROW_MEMORY_V2_FORMAL_BOX_START_DATE', '').strip()
    if value and date.fromisoformat(value).isoformat() != value:
        raise ValueError('invalid_formal_box_start_date')
    return value


def for_day(active_date, *, memory_db_path=None):
    start = start_date()
    return bool(start and active_date >= start) or active_date in published_dates(memory_db_path)


def published_dates(memory_db_path, namespace='mainline'):
    """Read the published generation, never an unpromoted trial batch.

    The encoder marker preserves the format when a later source deletion
    publishes an empty day. Existing nonempty receipts use their batch contract.
    """
    from contextlib import closing
    from pathlib import Path
    import sqlite3
    from .repair_batches import effective_batch_ids, latest_repair
    if memory_db_path is None or not Path(memory_db_path).is_file():
        return frozenset()
    with closing(sqlite3.connect(Path(memory_db_path).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='encoding_batches'").fetchone():
            return frozenset()
        dates = {row[0] for row in db.execute('SELECT DISTINCT active_date FROM encoding_batches '
            'WHERE source_namespace=? AND prompt_version=? AND status=?', (namespace, FINAL_VERSION, 'completed'))}
        result = set()
        for day in dates:
            receipt = latest_repair(db, day, namespace)
            ids = effective_batch_ids(db, day, namespace)
            contracts = [db.execute('SELECT prompt_version FROM encoding_batches WHERE id=?', (bid,)).fetchone()
                         for bid in ids]
            if ((receipt and contracts and all(row and row[0] == FINAL_VERSION for row in contracts))
                    or (not ids and receipt and receipt['repair_encoder_version'].endswith('+' + VERSION))):
                result.add(day)
        return frozenset(result)


def for_paths(active_date, memory_paths):
    return for_day(active_date) or any(active_date in published_dates(path) for path in memory_paths)


def is_version(version):
    return version in {DRAFT_VERSION, FINAL_VERSION}


def storage_day(source, day, config):
    """A session transaction owns the full day manifest and N semantic boxes."""
    from .replay import ReplayPlanner, estimate_tokens
    planner = ReplayPlanner(source, replace(config, prompt_version=FINAL_VERSION))
    sessions = {}
    for row in source.read_active_date(day.active_date, roles=config.roles):
        sessions.setdefault(row.session_id, []).append(row)
    batches = tuple(planner._build_batch(rows, sum(estimate_tokens(m.content) for m in rows),
                                         'formal_day_session') for rows in sessions.values())
    return replace(day, batches=batches)
