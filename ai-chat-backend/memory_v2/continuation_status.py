"""Read-only progress of one settled day; no scheduling or model calls."""
from contextlib import closing
from pathlib import Path
import sqlite3


def read_progress(db_path, *, source_namespace='mainline'):
    from .continuation_pages import pending_rows, tables_available
    from .continuation_priority import reserve_refs
    from .continuation_page_store import load_page
    from .day_settlement import DAY_SETTLEMENT_VERSION, BOX_DAY_SETTLEMENT_VERSION
    from .episode_node_continuation import read_episode_node_progress
    node_progress = read_episode_node_progress(db_path, source_namespace=source_namespace)
    with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA query_only=ON')
        if not tables_available(connection):
            return {'status': 'unavailable', 'episode_nodes': node_progress}
        # A newer compact-only operator revision has no continuation inventory.
        # Read the receipt maintained by the continuation runner, not that view.
        from .repair_batches import current_settlement_clause
        row = connection.execute('SELECT s.id,s.active_date FROM day_settlements s WHERE source_namespace=? '
                                 'AND (settlement_version IN (?,?) OR settlement_version LIKE ? OR settlement_version LIKE ?) AND ' +
                                 current_settlement_clause(connection) +
                                 ' ORDER BY active_date DESC,created_at DESC LIMIT 1',
                                 (source_namespace, DAY_SETTLEMENT_VERSION, BOX_DAY_SETTLEMENT_VERSION,
                                  DAY_SETTLEMENT_VERSION + '+day-repair-v2-%', BOX_DAY_SETTLEMENT_VERSION + '+day-repair-v2-%')).fetchone()
        if row is None:
            return {'status': 'not_started', 'episode_nodes': node_progress}
        pending = pending_rows(connection, row['id'])
        reserve = reserve_refs(connection, row['id'])
        reserved = sum(r['candidate_ref'] in reserve for r in pending)
        result = {'active_date': row['active_date'], 'remaining_count': len(pending),
                  'routine_count': len(pending) - reserved, 'reserve_count': reserved,
                  'committed_page_count': connection.execute('SELECT COUNT(*) FROM continuation_page_commits c '
                      'JOIN continuation_page_requests r ON r.id=c.page_id WHERE r.settlement_id=?', (row['id'],)).fetchone()[0],
                  'episode_nodes': node_progress}
        try:
            page, saved, _, attention = load_page(connection, row['id'], False, reserve=reserve)
        except ValueError:
            return {**result, 'status': 'needs_replan'}
        return {**result, 'status': ('attention_required' if attention else 'pending' if page
                                     else 'reserve_only' if reserved else 'complete'),
                'next_page_candidate_count': len(page.receipts) if page else 0,
                'has_saved_validated_output': saved is not None}


def configured_progress():
    try:
        from .online_ingest import configuration_from_environment
        configuration = configuration_from_environment()
        if configuration is None:
            return {'status': 'disabled'}
        return read_progress(configuration.memory_db_path)
    except (OSError, ValueError, sqlite3.Error):
        return {'status': 'unavailable'}
