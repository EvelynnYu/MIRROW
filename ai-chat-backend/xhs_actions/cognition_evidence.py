"""Read bound private speech as it was identified when delivered to AI."""
from contextlib import closing
from pathlib import Path
import hashlib
import json
import sqlite3


def for_day(source_date, session, *, path=None, known=None):
    from cognition.social_identity import entity_binding
    from .direct_messages import DB
    path = Path(path or DB)
    if not path.is_file():
        return []
    if known is None:
        from cognition.other_book import entities
        known = entities()
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dm_sources'").fetchone():
            return []
        rows = db.execute("SELECT id, record FROM dm_sources WHERE session=? "
                          "AND json_extract(record,'$.identity_binding.active_date')=?", (session, source_date))
        result = {}
        for source, raw in rows:
            record = json.loads(raw)
            identity = record['identity_binding']
            if (identity.get('binding_status') != 'bound' or not identity.get('delivered_at')
                    or not identity.get('profile_id') or record.get('thread') != identity['profile_id']):
                continue
            speaker = entity_binding(identity.get('entity_id'), known)['entity_id']
            if not speaker:
                continue
            for index, message in enumerate(record.get('incoming_messages') or []):
                text = message.get('text')
                if not isinstance(text, str) or not text.strip():
                    continue
                key = json.dumps([session, source, index, speaker, text], ensure_ascii=False)
                eid = 'xhs-dm:' + hashlib.sha256(key.encode()).hexdigest()
                result[eid] = {'id':eid, 'speaker':speaker, 'text':text, 'source_kind':'xhs_dm',
                               'active_date':source_date, 'timestamp':identity['delivered_at'],
                               'identity_basis':'小红书私信来件原话，按交给AI时已确认的人物绑定归属；时间为实际读取时间。'}
    return sorted(result.values(), key=lambda row: row['timestamp'])
