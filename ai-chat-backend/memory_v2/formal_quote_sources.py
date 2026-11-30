"""Resolve missing quote declarations against contiguous owned text in one message."""
import json
import re
from bisect import bisect_right

from miband.history import NOTE_BODY_PREFIX
from .formal_box_parts import parts


_QUOTES = re.compile(r'“([^”]+)”|"([^"]+)"|「([^」]+)」|『([^』]+)』')


def prose_quotes(summary):
    return list(dict.fromkeys(m.group(m.lastindex) for m in _QUOTES.finditer(summary)))


def _speaker(row, quote):
    # The message author may be quoting someone else. Only an entire direct
    # utterance or the producer's recorded note body establishes a missing speaker.
    if row.role in ('user', 'assistant') and row.content.strip().rstrip('。！？.!?') == quote.strip().rstrip('。！？.!?'):
        return 'human' if row.role == 'user' else 'k'
    if row.role == 'event' and row.event_type == 'band_action':
        head, marker, body = row.content.partition(NOTE_BODY_PREFIX)
        if marker and head.startswith('[手环行为记录] AI曾请求向人类伙伴的手环发送纸条；'):
            try:
                note = json.loads(body.removesuffix('。'))
            except ValueError:
                return None
            if isinstance(note, str) and quote in note:
                return 'k'
    return None


def recover(summary, group, by_ref):
    quotes = prose_quotes(summary)
    if not quotes:
        return [], [], []
    owned = set(group['owned_part_refs'])
    matches = {q: [] for q in quotes}
    for ref in group['source_refs']:
        row = by_ref[ref]
        segments = parts(ref, row.content)
        ends, end = [], 0
        for segment in segments:
            end += len(segment['text'])
            ends.append(end)
        for quote in quotes:
            start = row.content.find(quote)
            while start >= 0:
                first = bisect_right(ends, start)
                last = bisect_right(ends, start + len(quote) - 1)
                if all(p['ref'] in owned for p in segments[first:last + 1]):
                    matches[quote].append((row, segments[first]['ref']))
                    break
                start = row.content.find(quote, start + 1)
    verified, source_only, unresolved = [], [], []
    for quote, hits in matches.items():
        if not hits:
            unresolved.append(quote)
            continue
        speakers = {_speaker(row, quote) for row, _ in hits}
        row, part = hits[0]
        binding = {'quote': quote, 'source_message_id': row.message_id, 'part_ref': part}
        if len(speakers) == 1 and None not in speakers:
            verified.append({**binding, 'speaker': speakers.pop()})
        else:
            source_only.append({'quote': quote, 'sources': [
                {'source_message_id': r.message_id, 'part_ref': p, 'source_role': r.role} for r, p in hits]})
    return verified, source_only, unresolved
