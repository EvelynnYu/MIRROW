"""Existing authored Affect at a memory's source time, without renewing it."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

from .service import AffectService, _redact_prompt_text


def read_memory_history(path, sources):
    """Return source-linked historical marks; current intensity is not changed."""
    path = Path(path).resolve()
    empty = {'status': 'unavailable', 'by_event': {}}
    if not path.is_file():
        return empty
    by_key = {}
    for source in sources:
        by_key.setdefault((source.source_type, source.source_id), []).append(source)
    if not by_key:
        return {'status': 'available', 'by_event': {}}
    try:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA query_only=ON')
            db.execute('BEGIN')
            # JSON input keeps a whole active day independent of SQLite's bind limit.
            transitions = db.execute('''SELECT t.* FROM affect_transitions t
                WHERE t.owner='k_self' AND t.status='accepted' AND t.source_invalidated=0
                  AND t.operation IN ('add','reinforce','reappraise')
                  AND EXISTS (SELECT 1 FROM json_each(t.source_refs_json) r
                    WHERE json_extract(r.value,'$.source_id') IN (SELECT value FROM json_each(?)))
                  AND NOT EXISTS (SELECT 1 FROM affect_transitions n
                    WHERE n.component_id=t.component_id AND n.rowid>t.rowid
                      AND n.status='accepted' AND n.operation='correct')
                ORDER BY t.rowid''', (json.dumps([key[1] for key in by_key]),)).fetchall()
            revisions = {}

            def revision(ref):
                key = (ref.get('source_type'), ref.get('source_id'))
                if key not in revisions:
                    row = db.execute('SELECT * FROM affect_source_revisions WHERE source_type=? AND source_id=? '
                                     'ORDER BY source_revision DESC LIMIT 1', key).fetchone()
                    revisions[key] = dict(row) if row else {}
                row = revisions[key]
                return row if (row.get('status') == 'active' and type(ref.get('source_revision')) is int
                               and row.get('source_revision') == ref['source_revision']) else None

            result = {}
            for transition in transitions:
                state = json.loads(transition['after_json'])
                before = json.loads(transition['before_json'])
                if state.get('authorship') not in {'k_self_report', 'k_activity_settlement'}:
                    continue
                refs = [r for r in json.loads(transition['source_refs_json'])
                        if r.get('relation') in {'causal', 'self_report'}]
                if not refs or not all(revision(ref) for ref in refs):
                    continue
                for ref in refs:
                    key = (ref.get('source_type'), ref.get('source_id'))
                    row = revision(ref)
                    if ref.get('relation') != 'self_report' or row.get('owner') != 'k':
                        continue
                    for source in by_key.get(key, ()):
                        if key[0] == 'conversation_message':
                            digest = hashlib.sha256(_redact_prompt_text(source.content, 2000).encode('utf8', 'replace')).hexdigest()
                            if row.get('role') != 'assistant' or digest != row.get('content_hash'):
                                continue
                        elif key[0] == 'wander_settlement':
                            if row.get('role') != 'wander_settlement' or json.loads(row['metadata_json']).get('settled') is not True:
                                continue
                        else:
                            continue
                        previous_at = before.get('last_reinforced_at')
                        retained_later_state = bool(previous_at and state.get('last_reinforced_at') == previous_at
                            and AffectService._v2_now(previous_at) > AffectService._v2_now(row.get('occurred_at')))
                        mark = {'transition_id': transition['transition_id'], 'component_id': transition['component_id'],
                                'operation': transition['operation'], 'recorded_at': transition['created_at'],
                                'source_type': key[0], 'source_id': key[1], 'source_revision': ref['source_revision'],
                                'label': '' if retained_later_state else state.get('label', ''),
                                'reason': transition['reason'],
                                'family': '' if retained_later_state else state.get('family', ''),
                                'intensity': None if retained_later_state else state.get('initial_intensity'),
                                'source_at': row.get('occurred_at', ''),
                                'state_basis': 'recorded_reason_only' if retained_later_state else 'transition_snapshot'}
                        records = result.setdefault(source.event_id, [])
                        if mark not in records:
                            records.append(mark)
            return {'status': 'available', 'by_event': result}
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        return empty
