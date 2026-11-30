"""Read-time factual progress supplement to the immutable daily narration."""
import json

from .state_changes import validated_changes, render, VERSION


def read_progress(connection, active_date, authority_source):
    rows = connection.execute("""SELECT e.id,e.attributes_json,s.message_id,s.source_ts
        FROM events e LEFT JOIN event_sources s ON s.event_id=e.id
        WHERE e.active_date=? AND COALESCE((SELECT status FROM event_status_log
          WHERE event_id=e.id ORDER BY created_at DESC,id DESC LIMIT 1),'active')='active'
        ORDER BY s.source_ts,e.id,s.source_order""", (active_date,)).fetchall()
    events = {}
    for row in rows:
        event = events.setdefault(row['id'], {'changes': json.loads(row['attributes_json'] or '{}').get('state_changes', []),
                                              'source_ids': set(), 'times': []})
        if row['message_id']:
            event['source_ids'].add(row['message_id'])
            event['times'].append(row['source_ts'])
    events = {eid: event for eid, event in events.items() if event['changes']}
    if not events:
        return {}
    if authority_source is None:
        raise ValueError('day_progress_authority_missing')
    ids = tuple(dict.fromkeys(item.get('source_message_id') for e in events.values()
                             for item in e['changes'] if isinstance(item, dict) and item.get('source_message_id')))
    messages = {m.message_id: m for m in authority_source.read_message_ids(ids)}
    for event in events.values():
        changes = event['changes']
        valid = validated_changes(changes, messages, event['source_ids'])
        # Returning the old narration after withdrawing a correction could
        # resurrect the very claim it corrected. Use the existing raw fallback.
        if len(valid) != len(changes) or any(c.get('version') != VERSION for c in changes):
            raise ValueError('day_progress_source_changed')
    return events


def supplement(summary, event_ids, progress, seen):
    changes = []
    for eid in event_ids:
        for change in progress.get(eid, {}).get('changes', []):
            key = json.dumps(change, sort_keys=True, ensure_ascii=False)
            if key not in seen:
                seen.add(key)
                changes.append(change)
    changes.sort(key=lambda c: (c.get('reported_at', ''), c.get('source_row_id', 0)))
    return '\n'.join(filter(None, [summary, render(changes)]))


def carry_progress(projection, verified_compact):
    """Preserve validated progress when complete scene prose replaces the compact."""
    if not projection or projection is verified_compact or not verified_compact:
        return projection
    changes = verified_compact.get('source_bound_progress', [])
    if not changes:
        return projection
    items = [dict(item) for item in projection.get('items', [])]
    seen = set()
    for change in changes:
        key = json.dumps(change, sort_keys=True, ensure_ascii=False)
        if key in seen:
            continue
        seen.add(key)
        mid = change['source_message_id']
        from .perspective import render_aliases
        line = render_aliases(render([change]))
        target = next((item for item in items if mid in item.get('message_ids', [])), None)
        if target is not None:
            target['summary'] = '\n'.join(filter(None, [target.get('summary', ''), line]))
        else:
            items.append({'order': len(items), 'summary': line, 'event_ids': [], 'event_count': 0,
                'message_ids': [mid], 'source_count': 1, 'scene_ids': [],
                'start_ts': change['reported_at'], 'end_ts': change['reported_at'],
                'importance': 0.0, 'emotional_weight': 0.0, 'vividness': 0.0})
    return {**projection, 'items': items, 'source_bound_progress': changes}
