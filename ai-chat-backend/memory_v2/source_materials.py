"""Private source material frozen in the conversation authority, before paid work.

The original rows remain authoritative. A snapshot is usable only while its
raw-row fingerprint matches; formatter upgrades alone never change it.
"""
import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path

VERSION = 'memory-source-material-v1'
TABLE = 'memory_source_materials'
DDL = f'''CREATE TABLE IF NOT EXISTS {TABLE} (
    message_id TEXT NOT NULL, raw_digest TEXT NOT NULL,
    projection_version TEXT NOT NULL, material_json TEXT NOT NULL,
    material_digest TEXT NOT NULL, adoption TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY(message_id, raw_digest));'''


class SourceMaterialUnresolved(ValueError):
    def __init__(self):
        super().__init__('legacy_source_material_unresolved')


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':')).encode('utf8')).hexdigest()


def raw_digest(row):
    return digest(dict(row))


def _records(connection, ids):
    if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone():
        return {}
    records = {}
    ids = list(dict.fromkeys(ids))
    for offset in range(0, len(ids), 400):
        group = ids[offset:offset + 400]
        for row in connection.execute(f"SELECT * FROM {TABLE} WHERE message_id IN ({','.join('?' for _ in group)})", group):
            records.setdefault(row['message_id'], {})[row['raw_digest']] = dict(row)
    return records


def _decode(record):
    from .conversation_source import ConversationMessage
    value = json.loads(record['material_json'])
    if record['projection_version'] != VERSION or digest(value) != record['material_digest']:
        raise SourceMaterialUnresolved()
    for name in ('action_actor_ids', 'recorded_music', 'source_scope_ids'):
        value[name] = tuple(value.get(name, ()))
    value['personal_account_ranges'] = tuple(tuple(span) for span in value.get('personal_account_ranges', ()))
    return ConversationMessage(**value)


def read_materials(source, rows):
    if not rows:
        return []
    with source._connect() as connection:
        records = _records(connection, [row['message_id'] for row in rows])
    result = []
    for row in rows:
        versions = records.get(row['message_id'], {})
        fingerprint = raw_digest(row)
        if fingerprint in versions:
            message = _decode(versions[fingerprint])
            if message.event_type == 'wander_activity':
                from .source_sections import archived_reading_ranges
                message = replace(message, archived_reading_ranges=archived_reading_ranges(dict(row), message.content))
            if message.event_type == 'tool_event' and not message.committed_schedule:
                from .source_projection import committed_schedule_text
                message = replace(message, committed_schedule=committed_schedule_text(dict(row), message.content))
            result.append(message)
        else:
            message = source._row_to_message(row)
            # A known raw revision changed, even if rendered prose stayed equal.
            result.append(replace(message, raw_digest=fingerprint) if versions else message)
    return result


def has_unadopted_rows(source, active_date):
    with source._connect() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (TABLE,)).fetchone():
            return True
        return db.execute(f'SELECT 1 FROM conversation_messages c WHERE active_date=? '
                          f'AND NOT EXISTS(SELECT 1 FROM {TABLE} m WHERE m.message_id=c.message_id) LIMIT 1',
                          (active_date,)).fetchone() is not None


def _manifests(memory_db, active_date):
    if memory_db is None or not Path(memory_db).is_file():
        return {}
    with closing(sqlite3.connect(Path(memory_db).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='encoding_batch_sources'").fetchone():
            return {}
        from .repair_batches import effective_batch_ids
        ids = effective_batch_ids(db, active_date)
        if not ids:
            return {}
        generation = ' AND b.id IN (' + ','.join('?' for _ in ids) + ')'
        parameters = (active_date, *ids)
        result = {}
        from .uncited_source_revision import load_reviews, reviewed_source
        reviews = load_reviews(db, active_date=active_date)
        for row in db.execute('SELECT s.* FROM encoding_batch_sources s JOIN encoding_batches b ON b.id=s.batch_id '
                              "WHERE b.source_namespace='mainline' AND b.active_date=? AND b.status='completed'" + generation,
                              parameters):
            value = dict(reviewed_source(row, reviews))
            value.pop('batch_id'); value.pop('source_order')
            value.setdefault('raw_digest', '')
            result.setdefault(value['message_id'], []).append(value)
        return result


def _saved_sources(source, active_date, checkpoint_dirs):
    """Existing paid/in-flight receipts also bind unfinished legacy materials."""
    refs = []
    directories = {source.db_path.parent / '.formal-box-outputs', *map(Path, checkpoint_dirs)}
    for directory in directories:
        for path in directory.glob('*.json'):
            value = json.loads(path.read_text('utf8'))
            if value.get('status') == 'not_dispatched':
                continue
            refs.extend(value.get('identity', {}).get('sources', ()))
    cache = source.db_path.parent / 'scene_digests.db'
    if cache.is_file():
        with closing(sqlite3.connect(cache.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='scene_encodings'").fetchone():
                for row in db.execute('SELECT sources, context_sources FROM scene_encodings WHERE active_date=?', (active_date,)):
                    refs.extend(json.loads(row[0])); refs.extend(json.loads(row[1]))
    return [dict(ref, raw_digest=ref.get('raw_digest', '')) for ref in refs if ref['active_date'] == active_date]


def freeze_active_date(source, active_date, *, memory_db=None, expected_refs=(), message_ids=None, checkpoint_dirs=()):
    """Explicit write boundary; verify legacy manifests before adopting material.

    Legacy adoption proves the old source manifest, not an original provider
    request or historical metadata that was never recorded in that manifest.
    """
    with closing(sqlite3.connect(source.db_path, timeout=30)) as db:
        db.row_factory = sqlite3.Row
        try:
            db.execute('BEGIN IMMEDIATE')
            rows = db.execute(f'SELECT {source._fields} FROM conversation_messages WHERE active_date=? ORDER BY timestamp,id',
                              (active_date,)).fetchall()
            if message_ids is not None:
                rows = [row for row in rows if row['message_id'] in message_ids]
            records = _records(db, [row['message_id'] for row in rows])
            missing = [row for row in rows if raw_digest(row) not in records.get(row['message_id'], {})]
            manifests = _manifests(memory_db, active_date) if missing else {}
            if any(not records.get(row['message_id']) for row in missing):
                completed_ids = set(manifests)
                for ref in _saved_sources(source, active_date, checkpoint_dirs):
                    # A promoted completed revision supersedes older draft receipts.
                    if ref['message_id'] not in completed_ids:
                        manifests.setdefault(ref['message_id'], []).append(ref)
            # A plan made now cannot attest to the bytes of an older paid request.
            legacy_manifests = {key: list(value) for key, value in manifests.items()}
            for ref in expected_refs:
                manifests.setdefault(ref.message_id, []).append(asdict(ref))
            pending = []
            for row in rows:
                fingerprint = raw_digest(row)
                versions = records.get(row['message_id'], {})
                if fingerprint in versions:
                    _decode(versions[fingerprint])
                    continue
                message = source._row_to_message(row)
                if versions:
                    message = replace(message, raw_digest=fingerprint)
                old = manifests.get(message.message_id, [])
                if not versions and len({digest(ref) for ref in legacy_manifests.get(message.message_id, ())}) > 1:
                    raise SourceMaterialUnresolved()
                current = asdict(message.as_batch_source_ref())
                if not versions and any(current != ref for ref in legacy_manifests.get(message.message_id, ())):
                    raise SourceMaterialUnresolved()
                verified_legacy = not versions and current in old
                # Only a saved prior material can prove an actual edit after
                # adoption; an unexplained old projection drift is held for review.
                if old and current not in old and not any(
                    asdict(_decode(record).as_batch_source_ref()) in old for record in versions.values()
                ):
                    raise SourceMaterialUnresolved()
                # The first frozen generation retains existing batch/checkpoint
                # identities. Later raw edits carry their explicit new revision.
                value = asdict(message)
                value.pop('archived_reading_ranges')  # Derived from the same raw revision on read.
                pending.append((message.message_id, fingerprint, VERSION,
                    json.dumps(value, ensure_ascii=False, sort_keys=True), digest(value),
                    'verified_manifest' if verified_legacy else 'first_use', datetime.now(timezone.utc).isoformat()))
            if pending:
                db.execute(DDL)
                db.executemany(f'INSERT INTO {TABLE} VALUES (?,?,?,?,?,?,?)', pending)
            db.commit()
            return len(pending)
        except Exception:
            db.rollback()
            raise


def freeze_plan(source, plan):
    """Direct encoder callers freeze their exact already-planned material."""
    refs = tuple(plan.batch_sources)
    if not source.validate_batch_sources(refs):
        raise SourceMaterialUnresolved()
    freeze_active_date(source, plan.batch.active_date, expected_refs=refs,
                       message_ids={ref.message_id for ref in refs})
    if not source.validate_batch_sources(refs):
        raise SourceMaterialUnresolved()
