"""Read the current formal events as boxes, including promoted repair generations."""
from contextlib import closing
from dataclasses import asdict, replace
import sqlite3
from pathlib import Path

from .formal_box_policy import FINAL_VERSION, VERSION
from .models import EncodingBatch, digest_batch_sources
from .scene_planner import planner_for_ingest
from .store import MemoryV2Store


def attach_historical_affect(source, events, *, affect_path=None):
    from affect.memory_echo import MemoryFeelingSource
    from affect.memory_history import read_memory_history
    from .source_reviews import read_raw_rows
    import json
    raw = read_raw_rows(source.db_path, tuple({ref.message_id for event in events for ref in event.sources}))
    sources = []
    for event in events:
        for ref in event.sources:
            row = raw.get(ref.message_id, {})
            if row.get('role') == 'assistant':
                sources.append(MemoryFeelingSource(event.event_id, event.active_date,
                    'conversation_message', ref.message_id, row['content']))
            elif row.get('role') == 'event' and row.get('event_type') == 'wander_activity':
                for call in json.loads(row.get('tool_calls') or '[]'):
                    activity = (call.get('extra_data') or {}).get('execution_overview', {}).get('activity_id')
                    if activity and ref.message_id == 'activity_event_' + str(activity):
                        sources.append(MemoryFeelingSource(event.event_id, event.active_date, 'wander_settlement', str(activity)))
    history = read_memory_history(affect_path or source.db_path.parent / 'affect.db', sources)
    return tuple(replace(event, attributes={**event.attributes,
        'affect_history_status': history['status'], 'affect_history': history['by_event'].get(event.event_id, [])})
        for event in events)


def activities(events):
    """Same-day phase groups, ordered. One activity is one continuous experience.

    Phases share a parent fixed by day-end step one, so this grouping is read
    structure, never a second semantic judgement. Retrieval expands the whole
    activity before walking any cross-day continuation.
    """
    grouped = {}
    for event in events:
        identity = event.attributes.get('formal_activity_id')
        if identity:
            grouped.setdefault(identity, []).append(event)
    return {identity: tuple(sorted(items, key=lambda event: event.attributes.get('formal_phase_index', 0)))
            for identity, items in grouped.items()}


def load_day_events(source, active_date, memory_paths):
    """Return one complete current generation, never a union of old batches."""
    for raw_path in memory_paths:
        path = Path(raw_path).resolve()
        if not path.is_file():
            continue
        try:
            from .formal_box_policy import for_day
            if not for_day(active_date, memory_db_path=path):
                continue
            day = planner_for_ingest(source, memory_db_path=path).plan_active_date(active_date)
            if not day.batches:
                continue
            store = MemoryV2Store(path, initialise=False)
            events, complete = [], True
            with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
                db.row_factory = sqlite3.Row
                from .repair_batches import effective_batch_ids
                from .uncited_source_revision import load_reviews, reviewed_batch
                effective = set(effective_batch_ids(db, active_date))
                reviews = load_reviews(db, active_date=active_date)
                for plan in day.batches:
                    candidates = db.execute('SELECT * FROM encoding_batches WHERE source_namespace=? AND active_date=? '
                        'AND session_id=? AND prompt_version=? AND status=? ORDER BY rowid DESC',
                        (plan.batch.source_namespace, active_date, plan.batch.session_id, FINAL_VERSION,
                         'completed')).fetchall()
                    candidates = (reviewed_batch(row, reviews) for row in candidates if row['id'] in effective)
                    row = next((row for row in candidates if row['source_digest'] == plan.batch.source_digest), None)
                    if row is None:
                        complete = False
                        break
                    fields = {name: row[name] for name in EncodingBatch.__dataclass_fields__ if name != 'batch_id'}
                    batch = EncodingBatch(**fields, batch_id=row['id'])
                    loaded = store.load_completed_events(batch, batch_sources=plan.batch_sources,
                                                          batch_source_validator=source.validate_batch_sources)
                    if loaded is None:
                        complete = False
                        break
                    for event in loaded:
                        state = db.execute('SELECT status FROM event_status_log WHERE event_id=? '
                                           'ORDER BY created_at DESC,id DESC LIMIT 1', (event.event_id,)).fetchone()
                        if ((state and state['status'] != 'active')
                                or event.attributes.get('formal_box_version') != VERSION):
                            complete = False
                            break
                        events.append(event)
                if complete and source.validate_batch_sources(tuple(ref for plan in day.batches for ref in plan.batch_sources)):
                    from .source_reviews import stored_views
                    event_rows = [dict(db.execute('SELECT * FROM events WHERE id=?', (event.event_id,)).fetchone())
                                  for event in events]
                    reviews, _ = stored_views(db, event_rows, source.db_path)
                    current = tuple(replace(event, summary=reviews[event.event_id]['summary'],
                                         attributes=reviews[event.event_id]['attributes'])
                                 if event.event_id in reviews else event for event in events)
                    return attach_historical_affect(source, current)
        except (OSError, sqlite3.Error, ValueError):
            continue
    return None


def read_formal_material(source, day, time_boxes, memory_paths, *, session_id=None):
    events = load_day_events(source, day, memory_paths)
    if events is None:
        return None
    refs = tuple(ref for box in time_boxes for batch in box.batches for ref in batch.batch_sources)
    by_ref = {ref.message_id: ref for ref in refs}
    rows = {row.message_id: row for row in source.read_message_ids(tuple(by_ref))}
    parent = {ref.message_id: box.box_id for box in time_boxes for plan in box.batches for ref in plan.batch_sources}
    output, covered = [], set()

    def add(identity, selected, *, event=None):
        if session_id is not None and selected[0].session_id != session_id:
            return
        parents = list(dict.fromkeys(parent[ref.message_id] for ref in selected))
        segment = {'segment_id': identity, 'event_id': identity if event else '', 'parent_box_ids': parents,
            'parent_box_id': parents[0], 'stage': 'settled', 'kind': 'summary' if event else 'raw',
            'summary': event.summary if event else '', 'summary_contract': VERSION if event else '',
            'summary_source_message_ids': [ref.message_id for ref in selected] if event else [],
            'source_refs': [asdict(ref) for ref in selected], 'summary_source_refs': [asdict(ref) for ref in selected] if event else [],
            'source_count': len(selected), 'source_digest': digest_batch_sources(selected),
            'start_ts': selected[0].source_ts, 'end_ts': selected[-1].source_ts, 'vividness': 0.0,
            'communication_summaries': [], 'raw_reason': '' if event else 'non_event_source',
            'topic': event.attributes['topic'] if event else '', 'category': event.event_type if event else '',
            'keywords': event.attributes['keywords'] if event else [],
            'source_parts_version': event.attributes.get('source_parts_version', '') if event else '',
            'owned_source_parts': event.attributes.get('owned_source_parts', []) if event else [],
            'affect_history': event.attributes.get('affect_history', []) if event else [],
            'affect_history_status': event.attributes.get('affect_history_status', 'unavailable') if event else 'not_applicable',
            'messages': [{'message_id': ref.message_id, 'timestamp': rows[ref.message_id].timestamp,
                          'role': rows[ref.message_id].role, 'source_kind': rows[ref.message_id].source_kind,
                          'content': rows[ref.message_id].content} for ref in selected]}
        output.append({'box_id': identity, 'session_id': selected[0].session_id, 'parent_box_ids': parents,
                       'state': 'closed', 'digest_ready': bool(event), 'source_count': len(selected),
                       'source_digest': segment['source_digest'], 'segments': [segment]})

    for event in events:
        ids = {ref.message_id for ref in event.sources}
        selected = tuple(ref for ref in refs if ref.message_id in ids)
        if len(selected) != len(ids):
            return None
        add(event.event_id, selected, event=event)
        covered.update(ids)
    for box in time_boxes:
        selected = tuple(ref for batch in box.batches for ref in batch.batch_sources if ref.message_id not in covered)
        if selected:
            add('raw_' + box.box_id, selected)
    output.sort(key=lambda box: (box['segments'][0]['start_ts'], box['box_id']))
    if not source.validate_batch_sources(refs):
        raise ValueError('scene_material_source_changed')
    return {'version': VERSION, 'active_date': day, 'boxes': output, 'coverage': 'source_union',
            'source_count': len({ref['message_id'] for box in output for segment in box['segments'] for ref in segment['source_refs']}),
            'reconstruction': 'formal', 'time_box_count': len(time_boxes)}
