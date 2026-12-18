"""Recover a surviving self report without retaining a withdrawn report's clock."""
import json
import re
from datetime import datetime

from .active_day import LOCAL_TZ
from .reported_state import reported_state, HALF_LIVES


def _time(value):
    clock = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    return clock.replace(tzinfo=LOCAL_TZ) if clock.tzinfo is None else clock


def _label(value):
    return re.sub(r'[\s·・,，。.!！?？、_\-]+', '', str(value or '').casefold())


def _key(ref):
    return ref.get('source_type'), ref.get('source_id'), ref.get('source_revision', 1)


def surviving_self_report(db, folder, component, remaining):
    """Run inside the invalidation transaction, before historical payload scrub."""
    try:
        return _recover(db, folder, component, remaining)
    except (ValueError, TypeError, KeyError, OverflowError):
        return None


def _recover(db, folder, component, remaining):
    def valid(ref):
        source = db.execute('SELECT status FROM affect_source_revisions WHERE source_type=? AND source_id=? AND source_revision=?', _key(ref)).fetchone()
        return source and source['status'] == 'active'

    live = {_key(ref) for ref in remaining if valid(ref)}
    head = component.get('parent_transition_id')
    seen = set()
    for _ in range(256):
        if not head or head in seen:
            return None
        seen.add(head)
        row = db.execute('SELECT * FROM affect_transitions WHERE transition_id=?', (head,)).fetchone()
        if (not row or row['component_id'] != component['component_id'] or row['owner'] != 'k_self'
                or row['status'] != 'accepted' or row['source_invalidated']
                or row['operation'] not in {'add', 'reinforce', 'reappraise'}):
            return None
        after, before = json.loads(row['after_json']), json.loads(row['before_json'])
        if (_label(after.get('label')) != _label(component.get('label'))
                or after.get('target_id', '') != component.get('target_id', '')):
            return None
        refs = json.loads(row['source_refs_json'])
        roots = [ref for ref in refs if ref.get('relation') in {'self_report', 'causal'}]
        own = [ref for ref in roots if ref.get('relation') == 'self_report']
        if own and all(valid(ref) for ref in roots) and any(_key(ref) in live for ref in own):
            after['parent_transition_id'] = row['transition_id']
            recovered = reported_state(db, folder, after, normalize_label=_label, parse_time=_time)
            recovered['source_refs'] = [ref for ref in after.get('source_refs', []) if _key(ref) in live]
            recovered['reason'] = '未知原因'
            return recovered
        if row['operation'] != 'reinforce' or before.get('status') not in {'active', 'provisional'}:
            return None
        prior = reported_state(db, folder, before, normalize_label=_label, parse_time=_time)
        elapsed = max(0, (_time(after['last_reinforced_at']) - _time(prior['last_reinforced_at'])).total_seconds())
        half_life = float(prior.get('half_life_seconds') or HALF_LIVES.get(prior.get('persistence_class'), 10800))
        if float(prior.get('initial_intensity', 0)) * 2 ** (-elapsed / max(1, half_life)) < .08:
            return None
        head = row['parent_transition_id']
    return None
