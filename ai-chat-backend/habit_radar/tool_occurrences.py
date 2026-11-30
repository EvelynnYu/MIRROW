"""Execution IDs bound to their frozen tool-receipt text, never nearby prose."""
from hashlib import sha256

from memory_v2.formal_box_parts import VERSION as PARTS_VERSION
from memory_v2.source_projection import (
    _calls, _card_fact, memory_source_content, project_tool_event,
    SOURCE_PROJECTION_START_ACTIVE_DATE, RICH_DOMAIN_EVENT_START_ACTIVE_DATE,
)

ATTACHMENTS = {'generate_image': ('image', 'generation_id'), 'send_voice': ('voice', 'voice_id')}


def receipts(row):
    """Locate the existing projection's receipt prefix without changing its bytes."""
    if row.get('role') != 'assistant' or row.get('active_date', '') < SOURCE_PROJECTION_START_ACTIVE_DATE:
        return ()
    calls = _calls(row.get('tool_calls'))
    if not any(call.get('tool') in ATTACHMENTS for call in calls):
        return ()
    content = memory_source_content(row)
    digest = sha256(content.encode('utf8')).hexdigest()
    cursor, seen, result = 0, set(), []
    for ordinal, call in enumerate(calls):
        event_id = str(call.get('event_id') or '')
        key = event_id if event_id.startswith('tool_event:') else f'row:{ordinal}'
        if key in seen:
            continue
        seen.add(key)
        fact = (_card_fact(call, rich_domain_event=row['active_date'] >= RICH_DOMAIN_EVENT_START_ACTIVE_DATE)
                or project_tool_event(call))
        if not fact:
            continue
        text = f"[{call.get('completed_at') or row.get('timestamp') or ''}] {fact}"
        end = cursor + len(text)
        if content[cursor:end] != text:
            return ()
        tool = call.get('tool')
        extra = call.get('extra_data') or {}
        if tool in ATTACHMENTS and isinstance(extra, dict):
            kind, id_field = ATTACHMENTS[tool]
            identity = extra.get(id_field)
            if (isinstance(identity, str) and identity and call.get('status') == 'success'
                    and call.get('success') is True and extra.get('attachment_kind') == kind
                    and extra.get('attachment_status') == 'ready'):
                result.append({'occurrence': f'tool:{tool}:{identity}', 'content': content,
                               'content_digest': digest, 'start': cursor, 'end': end})
        cursor = end + 1  # The immutable projection joins receipt facts with a newline.
    return tuple(result)


def match(item, records):
    if (item.get('subject_id') != 'k' or item.get('temporal_status') != 'occurred'
            or item.get('source_parts_version') != PARTS_VERSION):
        return None
    start, end = item.get('span_start'), item.get('span_end')
    if type(start) is not int or type(end) is not int or start >= end:
        return None
    matches = {record['occurrence'] for record in records
               if record['content_digest'] == item.get('source_content_digest')
               and record['start'] <= start < end <= record['end']
               and sha256(record['content'][start:end].encode('utf8')).hexdigest() == item.get('span_digest')}
    return next(iter(matches)) if len(matches) == 1 else None
