"""Occurrence identity from formal boxes, shared evidence and actual receipts."""
import json
import re
from hashlib import sha256

from memory_v2.behavior_evidence import FORMAL_VERSION
from memory_v2.source_reviews import read_raw_rows
from .frequency import FrequencyEvidence


def behavior_label(label):
    # Different formal days use several labels for prompting someone to sleep.
    # Totals and ordinals must group the same witnessed behavior before counting days.
    if isinstance(label, str) and re.fullmatch(r'(?:催|劝|提醒|叮嘱|督促)(?:去)?睡(?:觉)?', label):
        return '催睡'
    return label


def receipt_occurrence(row):
    if row.get('role') != 'event' or row.get('event_type') != 'wander_activity':
        return None
    for call in json.loads(row.get('tool_calls') or '[]'):
        extra = call.get('extra_data') or {}
        overview = extra.get('execution_overview') or {}
        experience = extra.get('memory_experience') or {}
        identity, kind = overview.get('activity_id'), experience.get('activity_type')
        if (identity and kind and row['message_id'] == 'activity_event_' + str(identity)
                and experience.get('version') in {1, 2} and overview.get('state') == 'completed'
                and call.get('status') == 'success'
                # The producer marks timed sleep successful without nodes.
                # Other activities require their node completion receipts.
                and (kind == 'sleep' or (
                    (overview.get('execution_status_counts') or {}).get('succeeded', 0) > 0
                    and any(type(n) is int and n > 0
                            for n in (overview.get('completion_signals') or {}).values())))):
            return 'activity:' + str(kind), 'activity:' + str(identity)
    return None


def formal_evidence(source, events):
    raw = read_raw_rows(source.db_path, tuple({ref.message_id for event in events for ref in event.sources}))
    receipt_by_id = {mid: value for mid, row in raw.items() if (value := receipt_occurrence(row))}
    from .tool_occurrences import receipts as tool_receipts, match as tool_match
    tools_by_id = {mid: records for mid, row in raw.items() if (records := tool_receipts(row))}

    def tool_identity(item):
        return tool_match(item, tools_by_id.get(item['source_message_id'], ()))

    plain, receipts = [], []
    parents, witnesses = {}, {}

    def witness_key(item):
        location = ((item['source_parts_version'], item['span_start'], item['span_end'])
                    if item.get('source_parts_version') else item.get('source_paragraph')
                    or sha256(item.get('quote', '').encode()).hexdigest())
        return (item['subject_id'], item['behavior'], item['source_message_id'],
                item.get('source_content_digest', ''), location)

    def root(key):
        parents.setdefault(key, key)
        while parents[key] != key:
            parents[key] = parents[parents[key]]
            key = parents[key]
        return key

    for event in events:
        ids = {ref.message_id for ref in event.sources}
        for mid in ids.intersection(receipt_by_id):
            pattern, occurrence = receipt_by_id[mid]
            receipts.append(FrequencyEvidence('k', pattern, occurrence, event.event_id, mid,
                event.active_date, 'occurred', binding_basis='completed_activity_receipt'))
        if event.attributes.get('behavior_evidence_version') != FORMAL_VERSION:
            continue
        for item in event.attributes.get('behavior_evidence', []):
            mid = item.get('source_message_id')
            if item.get('version') != FORMAL_VERSION or mid not in ids:
                continue
            item = dict(item, behavior=behavior_label(item['behavior']))
            # A visit can include other concrete acts such as commenting.
            # Preserve these facets; activity totals are projected separately.
            group = item['subject_id'], item['behavior']
            # Step one already identifies phases of one continuous activity.
            # Repeated mentions in those phases remain one behavior occurrence.
            activity = event.attributes.get('formal_activity_id')
            sessions = sorted({getattr(ref, 'session_id', '') for ref in event.sources})
            occurrence_owner = ('formal_activity:' + sha256(json.dumps(
                [event.active_date, sessions, activity], ensure_ascii=False).encode()).hexdigest()
                if activity else event.event_id)
            occasion = event.attributes.get('formal_occasion_id')
            scope = event.attributes.get('formal_occasion_scope')
            if occasion and scope:
                # Explicit counting identity takes precedence over presentation
                # phases. Old events retain their existing activity/source rules.
                occurrence_owner = 'formal_occasion:' + sha256(json.dumps(
                    [scope, occasion], ensure_ascii=False).encode()).hexdigest()
            key = (*group, occurrence_owner)
            if item['temporal_status'] == 'occurred':
                witness = witness_key(item)
                parent = root(key)
                if witness in witnesses:
                    parents[root(witnesses[witness])] = parent
                witnesses[witness] = key
            plain.append((item, event, key))
    receipt_roots, receipt_boxes, tool_roots = {}, {}, set()
    for item, event, key in plain:
        if occurrence := tool_identity(item):
            receipt_roots.setdefault(root(key), set()).add(occurrence)
            tool_roots.add(root(key))
        if (item['temporal_status'] == 'occurred' and item['subject_id'] == 'k'
                and item['source_message_id'] in receipt_by_id):
            receipt_roots.setdefault(root(key), set()).add(receipt_by_id[item['source_message_id']][1])
            receipt_boxes.setdefault(key, set()).add(receipt_by_id[item['source_message_id']][1])
    receipt_witnesses = {}
    for item, event, key in plain:
        if item['temporal_status'] == 'occurred' and key in receipt_boxes:
            receipt = receipt_by_id.get(item['source_message_id'])
            identities = {receipt[1]} if receipt else receipt_boxes[key]
            receipt_witnesses.setdefault(witness_key(item), set()).update(identities)
    result = list(receipts)
    for item, event, key in plain:
        identity = root(key)
        occurrences = (receipt_roots.get(identity) or {identity[2]}
                       if item['temporal_status'] == 'occurred' else {''})
        if item['temporal_status'] == 'occurred' and item['subject_id'] == 'k':
            receipt = receipt_by_id.get(item['source_message_id'])
            tool = tool_identity(item)
            if tool:
                occurrences = {tool}
            elif receipt:
                occurrences = {receipt[1]}
            elif witness_key(item) in receipt_witnesses:
                occurrences = receipt_witnesses[witness_key(item)]
            elif identity in tool_roots or len(occurrences) > 1:
                # Shared grouping does not identify which execution an
                # otherwise unbound statement is revisiting.
                occurrences = {''}
        for occurrence in sorted(occurrences):
            result.append(FrequencyEvidence(item['subject_id'], item['behavior'], occurrence,
                event.event_id, item['source_message_id'], event.active_date, item['temporal_status'],
                source_content_digest=item.get('source_content_digest', ''), quote=item.get('quote', ''),
                span_start=item.get('span_start'), span_end=item.get('span_end'),
                binding_basis='completed_tool_receipt' if tool_identity(item) else 'box_with_shared_source_dedup'))
    return result
