"""Per-artifact isolated JSON storage bridge for opt-in workshop works."""
import json

from .store import now

MAX_STORAGE_BYTES = 64 * 1024


def install(store):
    with store.db() as db:
        db.execute(
            '''CREATE TABLE IF NOT EXISTS artifact_storage (
                artifact_id TEXT PRIMARY KEY,
                data_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            )'''
        )


def read(store, artifact_id):
    with store.db() as db:
        row = db.execute(
            'SELECT data_json, updated_at FROM artifact_storage WHERE artifact_id=?',
            (artifact_id,),
        ).fetchone()
    if not row:
        return {'artifact_id': artifact_id, 'data': {}, 'updated_at': None}
    try:
        parsed = json.loads(row['data_json'] or '{}')
    except (TypeError, ValueError):
        parsed = {}
    return {
        'artifact_id': artifact_id,
        'data': parsed if isinstance(parsed, dict) else {},
        'updated_at': row['updated_at'],
    }


def write(store, artifact_id, data):
    if not isinstance(data, dict):
        raise ValueError('storage_dict_required')
    encoded = json.dumps(data, ensure_ascii=False, allow_nan=False)
    if len(encoded.encode('utf-8')) > MAX_STORAGE_BYTES:
        raise ValueError('storage_too_large')
    timestamp = now()
    with store.db() as db:
        db.execute(
            '''INSERT INTO artifact_storage(artifact_id, data_json, updated_at)
               VALUES(?,?,?)
               ON CONFLICT(artifact_id) DO UPDATE SET
                   data_json=excluded.data_json,
                   updated_at=excluded.updated_at''',
            (artifact_id, encoded, timestamp),
        )
    return {'artifact_id': artifact_id, 'data': json.loads(encoded), 'updated_at': timestamp}


def clear(store, artifact_id):
    with store.db() as db:
        db.execute('DELETE FROM artifact_storage WHERE artifact_id=?', (artifact_id,))
    return {'artifact_id': artifact_id, 'data': {}, 'updated_at': None}
