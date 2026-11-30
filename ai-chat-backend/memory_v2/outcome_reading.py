"""Read a later decision in the same exchange when an outcome question finds its plan."""
from datetime import timedelta

from behavior_scheduler.bookshelf_search import sanitize_archive_text
from scene_manager.scene import configured_gap_minutes
from .conversation_source import digest_text
from .day_projection import render_k_facing_summary
from .formal_box_view import load_day_events
from .material_readers import Material
from .material_routing import dated_comparison
from .source_time import instant


def _spoken_turns(event, rows):
    turns = {}
    for part in event.attributes.get('owned_source_parts', ()):
        row = rows.get(part['source_message_id'])
        if row is None:
            return []
        piece = row.content[part['span_start']:part['span_end']]
        if digest_text(piece) != part['span_digest']:
            return []
        if row.role in ('user', 'assistant') and row.source_kind == 'chat':
            turns.setdefault(row.message_id, []).append(piece)
    return [''.join(pieces) for pieces in turns.values()]


def following_box(service, query, hit, projection, before):
    doc = hit.document
    if doc.source_layer != 'event' or len(doc.event_ids) != 1 or doc.event_ids[0] not in projection.rendered_event_ids:
        return None
    day = doc.active_date_from
    if not day or day != doc.active_date_to or day in query.exclude_active_dates:
        return None
    events = load_day_events(service.source.chat, day, service.memory_paths) or ()
    seed = next((e for e in events if e.event_id == doc.event_ids[0]), None)
    if not seed or not seed.sources:
        return None
    last = max(seed.sources, key=lambda ref: instant(ref.source_ts))
    end = instant(last.source_ts)
    until = min(before, end + timedelta(minutes=configured_gap_minutes()))
    excluded = set(query.exclude_message_ids)
    later = sorted((e for e in events if e.sources
                    and all(ref.session_id == last.session_id
                            and end < instant(ref.source_ts) < until for ref in e.sources)),
                   key=lambda e: min(instant(ref.source_ts) for ref in e.sources))[:2]
    later = [e for e in later if 'event:' + e.event_id not in query.exclude_document_ids
             and not any(ref.message_id in excluded for ref in e.sources)]
    if not later:
        return None

    # The day reader has validated the current generation. Compare each box
    # with both the found topic and the question, using only words it owns.
    ids = tuple(dict.fromkeys(ref.message_id for e in later for ref in e.sources))
    rows = {r.message_id: r for r in service.source.chat.read_message_ids(ids)}
    scorer = service.semantic_index
    same_topic = scorer.score(seed.attributes['topic'], [e.attributes['topic'] for e in later])
    # A named day and the already found topic corroborate a candidate. Its
    # own words still have to match the complete question, including the outcome.
    dated = query.date_from == query.date_to == day
    question = dated_comparison(query.text, before.date())[0] if dated else query.text
    candidates = []
    for event, topical in zip(later, same_topic, strict=True):
        if topical < .55:
            continue
        words = _spoken_turns(event, rows)
        if words:
            relevance = max(scorer.score_dialogue(question, words))
            if relevance >= (.42 if dated else .50):
                candidates.append((relevance, event))
    if not candidates:
        return None
    event = max(candidates, key=lambda item: item[0])[1]
    if event.event_id in projection.rendered_event_ids:
        return None
    summary = render_k_facing_summary(sanitize_archive_text(event.summary, limit=None))
    if not summary:
        return None
    text = f"{day} 稍后的记录：{summary}"
    return Material('event', 'event:' + event.event_id, text,
                    tuple(ref.message_id for ref in event.sources), (event.event_id,))
