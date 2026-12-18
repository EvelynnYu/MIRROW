"""Use verified half-day notes inside the ordinary, role-preserving push history."""
from datetime import datetime

from memory_v2.half_day_context import CHAT_PAUSE, ZONE
from time_utils import parse_ts
from .provider_presentation import INNER_RECORD_NAME


def compact_history(history, material, *, session_id, excluded=(), supplied=False, now=None):
    if not history or not material or material.get('reconstruction') != 'daytime':
        return history

    by_id = {m['_message_id'] for m in history if m.get('_message_id')}
    cutoff = (now or datetime.now(ZONE)) - CHAT_PAUSE
    recent = {m.get('_message_id') for m in history if parse_ts(m.get('_ts')) >= cutoff}
    # Keep the last personal exchange even after a long stretch of autonomous activity.
    refs_by_id = {ref['message_id']: ref for box in material['boxes'] for seg in box['segments']
                  for ref in seg['source_refs']}
    for m in reversed(history):
        mid = m.get('_message_id')
        ref = refs_by_id.get(mid, {})
        if (m.get('_section') == 'conversation_messages' and ref.get('source_kind') == 'chat'
                and not ref.get('source_event_type')):
            recent.add(mid)
            if m.get('role') == 'user':
                break

    excluded = set(excluded)
    replacements = {}
    for box in material['boxes']:
        for seg in box['segments']:
            if box['state'] != 'closed' or seg['stage'] != 'half_day' or seg['kind'] != 'summary':
                continue
            refs = seg['source_refs']
            ids = {ref['message_id'] for ref in refs}
            if (excluded.intersection(ids) or any(ref['session_id'] != session_id for ref in refs)
                    or (supplied and not ids.issubset(by_id))):
                continue
            covered = ids.intersection(by_id).difference(recent)
            if not covered:
                continue
            start = parse_ts(seg['start_ts']).astimezone(ZONE)
            end = parse_ts(seg['end_ts']).astimezone(ZONE)
            note = {'role': 'assistant', 'name': INNER_RECORD_NAME,
                    'content': f"[半日短记｜{start:%m-%d %H:%M} 至 {end:%m-%d %H:%M}]\n{seg['summary']}",
                    '_ts': seg['start_ts'], '_section': 'half_day_note'}
            for mid in covered:
                replacements[mid] = (seg['segment_id'], note)

    result, emitted = [], set()
    for message in history:
        replacement = replacements.get(message.get('_message_id'))
        if replacement is None:
            result.append(message)
        else:
            key, note = replacement
            if key not in emitted:
                result.append(note)
                emitted.add(key)
    return result
