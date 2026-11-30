"""Operator review of a corrected, uncited group summary in a settled formal batch."""
from dataclasses import replace

from .models import BatchSourceRef, SourceRef, digest_batch_sources


def load_reviews(db, *, batch_id=None, active_date=None):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='uncited_source_revisions'").fetchone():
        return {}
    sql = 'SELECT * FROM uncited_source_revisions'
    params = ()
    if batch_id is not None:
        sql, params = sql + ' WHERE batch_id=?', (batch_id,)
    elif active_date is not None:
        sql, params = sql + ' WHERE active_date=?', (active_date,)
    return {row['batch_id']: row for row in db.execute(sql, params)}


def reviewed_batch(row, reviews):
    review = reviews.get(row['id'])
    if review and row['source_digest'] == review['original_batch_digest']:
        return dict(dict(row), source_digest=review['reviewed_batch_digest'])
    return row


def reviewed_source(row, reviews):
    review = reviews.get(row['batch_id'])
    if (review and row['message_id'] == review['message_id']
            and row['content_digest'] == review['original_content_digest']
            and row['raw_digest'] == review['original_raw_digest']):
        return dict(dict(row), content_digest=review['reviewed_content_digest'],
                    raw_digest=review['reviewed_raw_digest'])
    return row
