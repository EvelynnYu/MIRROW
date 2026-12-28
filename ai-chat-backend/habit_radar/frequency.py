"""Two separate, source-backed frequency counts; uncertainty remains visible."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from hashlib import sha256


@dataclass(frozen=True)
class FrequencyEvidence:
    subject_id: str
    pattern_key: str
    occurrence_key: str
    discussion_key: str
    source_message_id: str
    source_date: str
    temporal_status: str
    source_content_digest: str = ""
    behavior_subject: str = ""
    behavior_type: str = ""
    binding_basis: str = ""
    quote: str = ""
    span_start: int | None = None
    span_end: int | None = None


def occurrence_days(rows):
    """Index one actor and behavior by the active day of each witnessed action."""
    days = defaultdict(list)
    owners = {}
    for row in sorted(rows, key=lambda r: r.source_date):
        if not row.source_date or not row.occurrence_key or row.temporal_status != 'occurred':
            continue
        day = owners.setdefault(row.occurrence_key, row.source_date)
        if day == row.source_date:
            days[day].append(row)
    return dict(days)


def matching_behavior(signal, event_type, attributes):
    if attributes.get('source_update_report') is True:
        return None
    facets = {a.get('event_type') for a in attributes.get('event_aspects', [])
              if signal.source_message_id in a.get('source_message_ids', [])}
    if signal.behavior_subject:
        if signal.behavior_subject != 'human':
            return None
        if signal.behavior_type == event_type:
            return event_type, 'event'
        if signal.behavior_type in facets:
            return signal.behavior_type, 'facet'
        return None
    if len(facets | {event_type}) > 1:
        return None
    return event_type, 'legacy_event_anchor'


def count_frequencies(evidence, *, active_day_frequency=False):
    grouped = defaultdict(list)
    for item in evidence:
        grouped[item.subject_id, item.pattern_key].append(item)
    result = []
    for (subject, pattern), rows in sorted(grouped.items()):
        occurrences, discussions = set(), defaultdict(set)
        unresolved = set()
        for row in rows:
            if row.temporal_status not in {"occurred", "recollection"}:
                unresolved.add(row.source_message_id)
                continue
            if not row.occurrence_key:
                unresolved.add(row.source_message_id)
                continue
            occurrences.add(row.occurrence_key)
            discussions[row.occurrence_key].add(row.discussion_key)
        dates = sorted({row.source_date for row in rows if row.source_date})
        result.append({"subject_id": subject, "pattern_key": pattern,
                       "recorded_occurrences": len(occurrences),
                       "recorded_discussions": sum(len(values) for values in discussions.values()),
                       "revisited_occurrences": sum(len(values) > 1 for values in discussions.values()),
                       "unresolved_sources": len(unresolved),
                       "source_window_start": dates[0] if dates else "",
                       "source_window_end": dates[-1] if dates else "",
                       "count_scope": "recorded_sources_not_actual_life_totals"})
        if active_day_frequency:
            days = occurrence_days(rows)
            result[-1].update(recorded_days=len(days), multiple_occurrence_days=[
                day for day, entries in days.items() if len({r.occurrence_key for r in entries}) > 1])
    return result


def resolve_signals(signals, source, memory_paths):
    """Use existing event/thread anchors only, never invent semantic groups.

Dimension + event type is a coarse diagnostic category, not proof that all
such events are the same habit. A later semantic review may refine patterns.
"""
    from .source_lifecycle import _validated_sources
    from .extraction import DIMENSIONS
    from memory_v2.behavior_evidence import match as match_evidence, VERSION, FORMAL_VERSION
    signals, stale, current = _validated_sources(signals, source)
    eligible = [s for s in signals if s.dimension in DIMENSIONS and s.behavior_subject in {'', 'human'}]
    if not eligible:
        return (), stale
    digests = {s.source_message_id: current[s.source_message_id].as_batch_source_ref().content_digest
               for s in eligible}
    msg_ids = tuple(dict.fromkeys(digests))
    events_by_msg: dict[str, list[tuple[str, str, str, str, dict, str | None]]] = defaultdict(list)
    for raw_path in memory_paths:
        path = Path(raw_path).resolve()
        if not path.is_file():
            continue
        namespace = sha256(str(path).encode('utf8')).hexdigest()[:16]
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                db.row_factory = sqlite3.Row
                for start in range(0, len(msg_ids), 400):
                    chunk = msg_ids[start:start + 400]
                    placeholders = ",".join("?" for _ in chunk)
                    rows = db.execute(f"""SELECT s.message_id,bs.content_digest,e.id,e.subject_id,e.event_type,e.attributes_json,te.thread_id
                        FROM events e JOIN event_sources s ON s.event_id=e.id
                        JOIN encoding_batch_sources bs ON bs.batch_id=e.batch_id
                          AND bs.message_id=s.message_id
                        LEFT JOIN thread_events te ON te.event_id=e.id AND COALESCE((SELECT ts.status
                         FROM event_thread_status_log ts WHERE ts.thread_id=te.thread_id
                         ORDER BY ts.created_at DESC,ts.id DESC LIMIT 1),'active')='active'
                        WHERE s.message_id IN ({placeholders})
                        AND COALESCE((SELECT st.status FROM event_status_log st WHERE st.event_id=e.id
                          ORDER BY st.created_at DESC,st.id DESC LIMIT 1),'active')='active'""",
                        chunk).fetchall()
                    for row in rows:
                        mid = row["message_id"]
                        if row["content_digest"] != digests.get(mid):
                            continue
                        events_by_msg[mid].append((
                            namespace, row["id"], row["subject_id"], row["event_type"],
                            json.loads(row["attributes_json"] or "{}"), row["thread_id"],
                        ))
        except (sqlite3.Error, ValueError, OSError):
            continue
    scene_discussions: dict[tuple[str, str, str], str] = {}
    try:
        with source._connect() as scene_db:
            for signal in eligible:
                key = (signal.source_active_date, signal.source_session_id, signal.source_timestamp)
                if key in scene_discussions:
                    continue
                fallback = signal.source_active_date or signal.source_calendar_date
                try:
                    rows = scene_db.execute(
                        "SELECT id FROM conversation_scenes WHERE active_date=? AND session_id=? "
                        "AND julianday(start_ts)<=julianday(?) AND julianday(end_ts)>=julianday(?)",
                        (signal.source_active_date, signal.source_session_id,
                         signal.source_timestamp, signal.source_timestamp)).fetchall()
                    scene_discussions[key] = rows[0]["id"] if len(rows) == 1 else fallback
                except sqlite3.Error:
                    scene_discussions[key] = fallback
    except (AttributeError, sqlite3.Error):
        pass
    result = []
    for signal in eligible:
        matches = defaultdict(set)
        for namespace, event_id, subject_id, event_type, attributes, thread_id in events_by_msg.get(signal.source_message_id, ()):
            formal = attributes.get('behavior_evidence_version') == FORMAL_VERSION
            typed = attributes.get('behavior_evidence_version') in {VERSION, FORMAL_VERSION}
            status = signal.temporal_status
            if typed:
                match = match_evidence(signal, attributes, current[signal.source_message_id])
                if match is None:
                    continue
                behavior = (match[0], 'source_bound_behavior')
                # Both independent interpretations must support occurrence.
                status = match[1] if status in {'occurred', 'recollection'} else status
            else:
                if subject_id != 'human':
                    continue
                behavior = matching_behavior(signal, event_type, attributes)
            if behavior is None or behavior[0] in {'plan', 'preference', 'request', 'reflection'}:
                continue
            if not typed and not thread_id and attributes.get("temporal_basis") == "unresolved":
                continue
            if (status == "recollection" or signal.temporal_status == "recollection") and (formal or not thread_id):
                continue
            identity = ('thread:' + thread_id if thread_id and not formal else 'event:' + event_id)
            matches[namespace, identity, behavior[0], status].add(behavior[1])
        anchor = next(iter(matches)) if len(matches) == 1 else None
        # Without an exact scene identity, count one discussion per source day
        # conservatively. Never count each short reply as a new discussion.
        discussion = scene_discussions.get(
            (signal.source_active_date, signal.source_session_id, signal.source_timestamp),
            signal.source_active_date or signal.source_calendar_date,
        )
        result.append(FrequencyEvidence(
            "human", signal.dimension + ":" + (anchor[2] if anchor else "unresolved"),
            ":".join(anchor[:2]) if anchor else "", str(discussion), signal.source_message_id,
            signal.source_calendar_date, anchor[3] if anchor else signal.temporal_status,
            signal.source_content_digest, signal.behavior_subject, signal.behavior_type,
            '+'.join(sorted(matches[anchor])) if anchor else 'unresolved', signal.quote,
        ))
    return tuple(result), stale


def project_signals(signals, source, memory_paths):
    """Body-free diagnostics over the same source-bound identities used in review."""
    result, stale = resolve_signals(signals, source, memory_paths)
    return {"groups": count_frequencies(result), "stale_reasons": stale,
            "semantics": "coarse_event_categories_not_verified_habit_patterns",
            "discussion_unit": "scene_when_available_otherwise_source_day"}


def project_formal_behaviors(source, memory_paths, *, active_dates=None, hours=None, include_examples=False):
    """Count source-backed occurrences, not retrieval hits or whole chains."""
    from memory_v2.formal_box_policy import for_day, published_dates
    from memory_v2.formal_box_view import load_day_events
    from .formal_frequency import formal_evidence
    evidence, complete, unavailable = [], [], []
    occasions = {}
    migrated = set().union(*(published_dates(path) for path in memory_paths))
    for day in sorted(set(active_dates if active_dates is not None else source.list_active_dates())):
        if not for_day(day) and day not in migrated:
            continue
        events = load_day_events(source, day, memory_paths)
        if events is None:
            unavailable.append(day)
            continue
        complete.append(day)
        rows = formal_evidence(source, events)
        if hours is not None:
            from time_utils import TIMEZONE, parse_ts
            from zoneinfo import ZoneInfo
            zone = ZoneInfo(TIMEZONE)
            allowed = {ref.message_id for event in events for ref in event.sources
                       if parse_ts(ref.source_ts).astimezone(zone).hour in hours}
            rows = [item for item in rows if item.source_message_id in allowed]
        if include_examples:
            occasions.update({event.event_id: event.attributes['formal_occasion_topic'] for event in events
                              if event.attributes.get('formal_occasion_topic')})
        evidence.extend(rows)
    activities = [item for item in evidence if item.binding_basis == 'completed_activity_receipt']
    behaviors = [item for item in evidence if item.binding_basis != 'completed_activity_receipt']
    groups = count_frequencies(behaviors, active_day_frequency=True)
    if include_examples:
        shared = defaultdict(lambda: defaultdict(set))
        for item in behaviors:
            if item.occurrence_key and item.discussion_key in occasions:
                key = item.subject_id, item.pattern_key
                shared[key][item.occurrence_key].add(item.discussion_key)
        for group in groups:
            instances = shared[group['subject_id'], group['pattern_key']].values()
            boxes = max(instances, key=len, default=set())
            if len(boxes) > 1 and len({occasions[bid] for bid in boxes}) == 1:
                group['shared_example'] = {'topic': occasions[next(iter(boxes))], 'event_ids': sorted(boxes)}
    return {'groups': groups, 'activity_groups': count_frequencies(activities),
            'complete_dates': complete,
            'unavailable_dates': unavailable, 'semantics': 'source_bound_formal_behavior_labels',
            'discussion_unit': 'formal_box', 'frequency_unit': 'distinct_occurrence_active_day',
            'count_unit': 'shared_source_occurrence_or_execution_receipt',
            'activity_semantics': 'completed_activity_instances; not additive to behavior groups',
            'historical_unencoded_dates_included': False}
