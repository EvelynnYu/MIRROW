"""Incremental source-backed reading notes for the open day. Formal memory reads the originals."""
from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from time_utils import TIMEZONE, parse_ts
from .conversation_source import digest_messages


START_DATE = '2026-12-01'
MIN_CHARS = 4000
BUSY_CHARS = 16000
CHAT_PAUSE = timedelta(minutes=15)
ZONE = ZoneInfo(TIMEZONE)
SCHEMA = {'type': 'object', 'properties': {'summary': {'type': 'string'}},
          'required': ['summary'], 'additionalProperties': False}
GUIDANCE = ('把这半天写成一份供 AI 今天继续聊天、守候和漫想时阅读的短记。'
            '按先后写几小段，交代人类伙伴说了什么、AI 做了什么和后来怎样。'
            '具体名字、数字、时间、改口、还没办完的事留准确。分清提议、约好、已经做完。'
            'AI 主动发过的消息写清是他发的。相近往返合写，重要原话可短引。只返回 summary。')


def windows(day, rows):
    noon = datetime.combine(datetime.fromisoformat(day).date(), time(12), ZONE)
    midnight = noon + timedelta(hours=12)
    result = [[], [], []]
    for row in rows:
        stamp = parse_ts(row.timestamp)
        period = 0 if stamp < noon else 1 if stamp < midnight else 2
        result[period].append(row)
    return (noon, midnight), result


def chat_is_quiet(rows, now):
    from chat_turn_guard import get_chat_turn_guard
    if get_chat_turn_guard().is_running():
        return False
    return not any(parse_ts(r.timestamp) > now - CHAT_PAUSE for r in rows
                   if r.role == 'user' or (r.role == 'assistant' and r.source_kind == 'chat' and not r.event_type))


def _records(group):
    return [[parse_ts(row.timestamp).astimezone(ZONE).strftime('%m-%d %H:%M'), row.role,
             row.source_kind, row.event_type, row.content] for row in group]


def _messages(group):
    return [{'role': 'system', 'content': GUIDANCE},
            {'role': 'user', 'content': json.dumps(_records(group), ensure_ascii=False, separators=(',', ':'))}]


def _split_at_source_boundary(span):
    """Keep each source intact; balance by text size when sources differ in length."""
    total = sum(len(row.content) for row in span)
    running = 0
    offsets = []
    for i, row in enumerate(span[:-1], 1):
        running += len(row.content)
        offsets.append((abs(total - 2 * running), i))
    return min(offsets)[1]


def _next_batches(cache, day, period, group, eligible, minimum, report):
    """Select unclaimed source ranges. A split child is always terminal."""
    root = cache.half_day_notes(day).get(period)
    if root is None:
        return [(0, eligible, 'root')] if sum(len(r.content) for r in eligible) >= minimum else []
    entries = [(0, *root, 'root')]
    entries += [(i, digest, state, summary, n, 'split' if recovery else 'append')
                for i, digest, state, summary, n, recovery in cache.half_day_chunks(day, period)]
    claimed_children = {i for i, _, _, _, _, kind in entries if kind == 'split'}
    known_end = 0
    repairs = []
    source_shifted = False
    for start, fingerprint, state, _, count, kind in entries:
        known_end = max(known_end, start + count)
        span = group[start:start + count]
        valid = len(span) == count and digest_messages(span) == fingerprint
        if state == 'awaiting_idle':
            state = 'ready' if valid else 'source_changed'
            if kind == 'root':
                cache.release_half_day(day, period, fingerprint, state)
            else:
                cache.release_half_day_chunk(day, period, start, fingerprint, state)
        if not valid:
            source_shifted = True
            continue
        if state == 'ready':
            report['reused_batches'] += 1
        if kind == 'split' or count < 2:
            continue
        if state == 'truncated' or (kind == 'root' and state == 'unavailable'
                                    and cache.half_day_note_was_truncated(day, period)):
            cut = _split_at_source_boundary(span)
            for offset, part in ((start, span[:cut]), (start + cut, span[cut:])):
                if offset not in claimed_children:
                    repairs.append((offset, part, 'split'))
    if repairs:
        return repairs[:2]
    if source_shifted:
        return []
    tail = eligible[known_end:]
    return [(known_end, tail, 'append')] if sum(len(r.content) for r in tail) >= minimum else []


async def digest(source, cache, day, *, now=None, model_call=None):
    from .source_notes_provider import call
    from .experiment import _safe_usage

    def clock():
        return now if now is not None else datetime.now(ZONE)

    report = dict(status='complete', encoded_batches=0, reused_batches=0, request_count=0,
                  prompt_tokens=0, completion_tokens=0)
    age = (clock().astimezone(ZONE).date() - datetime.fromisoformat(day).date()).days
    if age not in (0, 1):
        return report

    async def read():
        current = await asyncio.to_thread(source.read_active_date, day)
        at = clock()
        return [r for r in current if parse_ts(r.timestamp) <= at]

    rows = await read()
    ends, groups = windows(day, rows)
    if age == 1 and not groups[2]:
        return report
    for period, end in enumerate((*ends, None)):
        at = clock()
        if not chat_is_quiet(rows, at):
            break
        group = groups[period]
        if not group:
            continue
        if end is None or at < end:
            eligible = [r for r in group if parse_ts(r.timestamp) <= at - CHAT_PAUSE]
            minimum = BUSY_CHARS
        else:
            eligible = group if any(groups[period + 1:]) else []
            minimum = MIN_CHARS
        for start, batch, kind in _next_batches(cache, day, period, group, eligible, minimum, report):
            fingerprint = digest_messages(batch)
            if kind == 'split':
                rows = await read()
                _, groups = windows(day, rows)

            def matches(current):
                span = current[start:start + len(batch)]
                return len(span) == len(batch) and digest_messages(span) == fingerprint

            if not chat_is_quiet(rows, clock()) or not matches(groups[period]):
                break
            if kind == 'root':
                claimed = cache.claim_half_day(day, period, fingerprint, len(batch))
            else:
                claimed = cache.claim_half_day_chunk(day, period, start, fingerprint, len(batch),
                                                     recovery=kind == 'split')
            if not claimed:
                continue
            suffix = '' if kind == 'root' else f'_{kind}_{start}'
            report['request_count'] += 1
            usage, summary, status = {}, '', 'unavailable'
            try:
                result = await (model_call or call)(_messages(batch), schema=SCHEMA, max_tokens=16384,
                    task_id=f'memory_half_day_{day}_{period}{suffix}')
                usage = _safe_usage(result.usage) or {}
                rows = await read()
                _, groups = windows(day, rows)
                if not matches(groups[period]):
                    status = 'source_changed'
                elif str(result.finish_reason).lower() in {'length', 'max_tokens', 'max_output_tokens'}:
                    status = 'truncated'
                elif result.status == 'ok':
                    value = json.loads(result.raw_content)
                    if isinstance(value, dict) and isinstance(value.get('summary'), str):
                        summary = value['summary'].strip()
                    if summary:
                        status = 'ready' if chat_is_quiet(rows, clock()) else 'awaiting_idle'
            except (ValueError, OSError, RuntimeError, TimeoutError):
                pass
            if kind == 'root':
                cache.finish_half_day(day, period, fingerprint, status, summary, usage)
            else:
                cache.finish_half_day_chunk(day, period, start, fingerprint, status, summary, usage)
            report['encoded_batches'] += int(status == 'ready')
            for field in ('prompt_tokens', 'completion_tokens'):
                report[field] += int(usage.get(field) or 0)
            if status != 'ready':
                report['raw_fallback'] = status
    return report


def _box(key, visible, summary=''):
    fingerprint = digest_messages(visible)
    ids = [r.message_id for r in visible]
    segment = {'segment_id': key + '_' + fingerprint[:16], 'parent_box_id': key, 'stage': 'half_day',
               'kind': 'summary' if summary else 'raw', 'summary': summary,
               'source_digest': fingerprint, 'source_count': len(ids), 'vividness': 0,
               'start_ts': visible[0].timestamp, 'end_ts': visible[-1].timestamp,
               'source_refs': [asdict(r.as_batch_source_ref()) for r in visible],
               'summary_source_message_ids': ids if summary else [],
               'messages': [dict(message_id=r.message_id, role=r.role, timestamp=r.timestamp,
                                 source_kind=r.source_kind, content=r.content) for r in visible]}
    return {'box_id': key, 'state': 'closed' if summary else 'open', 'digest_ready': bool(summary),
            'source_count': len(ids), 'source_digest': fingerprint, 'segments': [segment]}


def material(day, rows, notes, *, corrected=(), session_id=None, cache=None):
    """Project verified spans independently. Gaps and new turns keep their original sources."""
    _, groups = windows(day, rows)
    boxes = []
    for period, group in enumerate(groups):
        key = f'half_{day}_{period}'
        summaries = []
        note = notes.get(period)
        if note and note[1] == 'ready':
            prefix = group[:note[3]]
            if (len(prefix) == note[3] and digest_messages(prefix) == note[0]
                    and all(session_id is None or r.session_id == session_id for r in prefix)
                    and not any(r.message_id in corrected for r in prefix)):
                summaries.append((0, note[3], note[2], key))
        chunks = cache.half_day_chunks(day, period) if cache is not None else []
        for start, digest, state, summary, count, _recovery in chunks:
            batch = group[start:start + count]
            if (state != 'ready' or len(batch) != count
                    or digest_messages(batch) != digest
                    or any(row.message_id in corrected for row in batch)
                    or not all(session_id is None or row.session_id == session_id for row in batch)):
                continue
            summaries.append((start, start + count, summary, f'{key}_{start}'))
        position = 0
        for start, end, summary, box_key in sorted(summaries):
            if start < position:
                continue
            raw = [row for row in group[position:start] if session_id is None or row.session_id == session_id]
            if raw:
                boxes.append(_box(f'{key}_{position}_raw', raw))
            batch = group[start:end]
            boxes.append(_box(box_key, batch, summary))
            position = end
        raw = [row for row in group[position:] if session_id is None or row.session_id == session_id]
        if raw:
            boxes.append(_box(key + '_raw', raw))
    return {'version': 'half-day-v1', 'active_date': day, 'boxes': boxes, 'coverage': 'exact_source_partition',
            'source_count': sum(b['source_count'] for b in boxes), 'reconstruction': 'daytime'}
