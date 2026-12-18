"""Read durable day-end outcomes without executing or retrying their work."""
import json
import sqlite3
from contextlib import closing


def pending_brief_count(root, receipt):
    """A later publication of the same projection supersedes its daily count."""
    count = receipt.get('pending_theme_count', 0)
    if count and receipt.get('source_revision'):
        try:
            current = json.loads((root / 'data/cognition_brief/current.json').read_text('utf-8'))
        except (OSError, ValueError):
            return count
        if current.get('source_revision') == receipt['source_revision']:
            count = current.get('pending_theme_count', count)
    return count


def social_completion(root, source_date):
    """The committed daily decision survives edits or deletion of its post."""
    db_path = root / 'events/social_feed.db'
    if not db_path.exists():
        return None
    try:
        with closing(sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            row = db.execute(
                'SELECT action, created_at FROM social_daily_summary_decisions '
                'WHERE target_date=?', (source_date,)).fetchone()
    except (OSError, sqlite3.Error):
        return None
    if row and row[0] in {'post', 'none'}:
        return {'source': 'social_daily_summary_decisions', 'source_date': source_date,
                'action': row[0], 'created_at': row[1]}
    return None


def habit_observation(source_date, root_receipt, root_id, previous):
    """A daily root owns its habit counts; unrelated child runs cannot clear it."""
    from cognition.habit_diagnostics import public_fields
    from cognition.habit_completion import resolve
    root_receipt = resolve(root_receipt)
    fields = public_fields(root_receipt)
    counts = fields.get('habit_review')
    from cognition.habit_book_progress import MODE as integrated_habits
    if counts and counts['pending'] > 0 and root_receipt.get('habit_contract') != integrated_habits:
        return {'date': source_date, 'lane': 'habit', 'code': 'habit_review_pending',
                'root_id': root_id, **fields,
                'detail_reason': f"已处理 {counts['completed']} 项，仍有 {counts['pending']} 项待审。",
                'updated_at': root_receipt.get('completed_at') or root_receipt.get('started_at', '')}
    if previous and not previous.get('resolved'):
        if fields.get('habit_complete') and previous.get('root_id') == root_id:
            previous['resolved_by'] = {'source': 'cognition_daily_runs', 'root_id': root_id,
                                       'source_date': source_date, 'habit_complete': True}
        else:
            # A new or incomplete root is not proof that the bound run finished.
            return {k: v for k, v in previous.items()
                    if k not in {'id', 'revision', 'resolved', 'acknowledged', 'resolved_by'}}
    return None
