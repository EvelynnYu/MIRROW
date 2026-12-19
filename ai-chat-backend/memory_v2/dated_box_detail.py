"""Find a few complete box summaries for a factual question about one past day."""
from collections import Counter
from zoneinfo import ZoneInfo
import re

from time_utils import TIMEZONE
from .continuation_content import content_terms
from .day_boxes import load_day_boxes
from .material_readers import Material
from .material_routing import (CLOCK, EXAMPLES, dated_comparison,
                               match_day_period, matches_active_period)
from .source_time import instant


_HOURS = dict(zip('零 一 二 三 四 五 六 七 八 九 十 十一 十二 十三 十四 十五 十六 十七 十八 十九 二十 二十一 二十二 二十三'.split(), range(24)))
_HOURS['两'] = 2
_FACT = ('那件事当时为什么要这样做，最后做成了吗？', '那时我做完一件事之后接着做了什么？',
         '当时提到的几样东西分别是什么？')


def select_details(rows, question, day, scorer, limit, *, required_parts=(),
                   period=(), active_date_only=False):
    """Use real source times, distinctive words for this day, and the box text."""
    clock = CLOCK.search(question)
    minute = (int(clock[1]), int(clock[2])) if clock else None
    matched_period = tuple(period) if period else ((match_day_period(question) or (None, ()))[1])
    spoken = re.search(r'(?<![\d零一二两三四五六七八九十])([零一二两三四五六七八九十]{1,3}|\d{1,2})点', question)
    hours = None
    if spoken:
        n = spoken[1]
        hour = int(n) if n.isdigit() else _HOURS.get(n)
        if hour is not None and hour < 24:
            hours = {hour % 12, hour % 12 + 12} if 1 <= hour <= 12 else {hour}
    zone = ZoneInfo(TIMEZONE)
    options = []
    for row in rows:
        def _stamp_ok(ts):
            s = instant(ts).astimezone(zone)
            if minute is not None and (s.hour, s.minute) != minute:
                return False
            if hours is not None and s.hour not in hours:
                return False
            if matched_period and active_date_only:
                return matches_active_period(ts, day, matched_period)
            if s.date().isoformat() != day:
                return False
            return (not matched_period) or (s.hour in matched_period)

        if any(_stamp_ok(ts) for ts in row['source_times']):
            options.append(row)
    if not options or limit < 1:
        return []
    if required_parts:
        supported = None
        for part in required_parts:
            ids = {row['event_ids'][0] for row in _rank_details(options, part, scorer, limit)}
            supported = ids if supported is None else supported & ids
            if not supported:
                return []
        options = [row for row in options if row['event_ids'][0] in supported]
    return _rank_details(options, question, scorer, limit, minute=minute, hours=hours)


def _rank_details(options, question, scorer, limit, *, minute=None, hours=None):
    terms = content_terms(question)
    texts = [row['topic'] + ' ' + row['summary'] for row in options]
    matches = [{word for word in terms if word in text.casefold()} for text in texts]
    counts = Counter(word for words in matches for word in words)
    body_scores = scorer.score(question, texts)
    title_scores = scorer.score(question, [row['topic'] or row['summary'] for row in options])
    ranked = []
    for idx, (body, title) in enumerate(zip(body_scores, title_scores, strict=True)):
        score = max(body, title)
        rare = any(counts[word] <= max(2, len(options) * .12) for word in matches[idx])
        if minute or (hours and score >= .42) or (rare and score >= .38) or score >= .54:
            ranked.append((float(score) + (.14 if rare else 0), idx))
    ranked.sort(reverse=True)
    margin = .15 if hours else .08
    cap = 6 if hours and re.search(r'哪几|哪些|分别|各是', question) else 4
    return [options[i] for score, i in ranked[:min(cap, limit)] if minute or score >= ranked[0][0] - margin]


def _scene_exchange(service, boxes, parts, day, before, session, limit):
    """Find the occasion, then return the actual turns around it in conversation order."""
    from behavior_scheduler.bookshelf_search import sanitize_archive_text

    if not boxes or limit < 1:
        return []
    scene, question = parts
    score = service.semantic_index.score
    box_scores = score(scene, [b['topic'] + ' ' + b['summary'] for b in boxes])
    shortlist = [boxes[i] for i in sorted(range(len(boxes)), key=box_scores.__getitem__, reverse=True)[:16]]
    phrases = list(dict.fromkeys(p.strip() for b in shortlist for p in re.split(r'[，,。；;！？\n]', b['summary'])
                                  if len(p.strip()) >= 4))
    if not phrases:
        return []
    cues = set().union(*(content_terms(p) for p, s in zip(phrases, score(scene, phrases), strict=True) if s >= .50))
    if not cues:
        return []
    # A shared term should identify an occasion within this day.
    cues = {t for t in cues if sum(t in b['summary'].casefold() for b in boxes) <= max(2, len(boxes) // 5)}
    if not cues:
        return []
    # These are direct original-message reads. Use published sources to locate a
    # conversation, and the chronicle to establish actual turn adjacency.
    mids = tuple(dict.fromkeys(mid for b in shortlist for mid in b['message_ids']))
    records = {r.message_id: r for r in service.source.read_message_ids(mids)
               if r.source_kind == 'chat' and r.session_id == session and r.calendar_date == day
               and r.role in ('user', 'assistant') and instant(r.timestamp) < before and r.content.strip()}
    cue_ids = {mid for mid, r in records.items() if any(t in r.content.casefold() for t in cues)}
    if not cue_ids:
        return []
    chat = service.source.chat
    ordered = sorted(records.values(), key=lambda r: (instant(r.timestamp), r.row_id))
    options = [r for i, r in enumerate(ordered) if r.role == 'user' and
               any(turn.message_id in cue_ids and (instant(turn.timestamp) - instant(r.timestamp)).total_seconds() <= 900
                   for turn in ordered[i:i+2])]
    if not options:
        return []
    compare_turns = getattr(service.semantic_index, 'score_dialogue', score)
    scores = compare_turns(scene, [r.content for r in options])
    best = max(range(len(options)), key=scores.__getitem__)
    if scores[best] < .34:
        return []
    start = options[best]
    window = chat.read_message_neighborhood(start.message_id, before=0, after=2, roles=('user', 'assistant'))
    turns = []
    for r in window:
        if r.message_id not in records or (instant(r.timestamp) - instant(start.timestamp)).total_seconds() > 900:
            break
        turns.append(r)
    if not any(r.message_id in cue_ids for r in turns[:2]):
        return []
    if question.startswith('我') and len([r for r in turns if r.role == 'user']) >= 2:
        turns = [r for r in turns if r.role == 'user']
    result = []
    for r in turns:
        who = '人类伙伴' if r.role == 'user' else 'K'
        spoken = sanitize_archive_text(r.content).strip()
        if spoken:
            excerpt = spoken if len(spoken) <= 270 else spoken[:269] + '…'
            local = instant(r.timestamp).astimezone(ZoneInfo(TIMEZONE))
            result.append(Material('original', r.message_id, f'{day} {local:%H:%M} {who}说：「{excerpt}」',
                                   (r.message_id,), ()))
    if limit < len(result) and len(result) == 3 and limit == 2:
        return [result[0], result[-1]]
    return result[:limit]


def read_dated_details(service, query, day, before, reference_date, limit, *, lane, session_id, required_parts=(),
                       allow_scene_originals=False):
    question = query.comparison_text or dated_comparison(query.text, reference_date)[0]
    if lane == 'day' and max(service.semantic_index.score(question, EXAMPLES['day'])) >= max(
            service.semantic_index.score(question, _FACT)):
        return []
    excluded = set(query.exclude_message_ids)
    rows = []
    source = service.source.chat
    active_date_only = getattr(query, 'date_basis', 'calendar_date') == 'active_date'
    period_match = match_day_period(query.text)
    period = tuple(getattr(query, 'requested_hours', ()) or (period_match[1] if period_match else ()))
    active_days = (day,) if active_date_only else source.active_dates_on_calendar_day(session_id, day)
    for active_day in active_days:
        if active_day in query.exclude_active_dates:
            continue
        value = load_day_boxes(active_day, memory_paths=service.memory_paths, authority_source=source,
                               include_source_times=True)
        if value and instant(value['created_at']) < before:
            rows.extend(row for row in value['items'] if row['summary'] and row['session_id'] == session_id
                        and not excluded.intersection(row['message_ids']))
    chosen = select_details(rows, question, day, service.semantic_index, limit,
                            required_parts=required_parts, period=period,
                            active_date_only=active_date_only)
    if not chosen and allow_scene_originals and len(required_parts) == 2:
        return _scene_exchange(service, rows, required_parts, day, before, session_id, limit)
    boxes = [Material('event', 'event:' + row['event_ids'][0], day + ' · ' + row['summary'],
                      tuple(row['message_ids']), tuple(row['event_ids'])) for row in chosen]
    clock = CLOCK.search(question)
    if not clock or not chosen:
        return boxes
    # A summary can omit the result of an action even when it owns the receipt.
    # At an explicitly named minute, prefer the action's actual return.
    from .dated_evidence import _receipt
    source_ids = tuple(dict.fromkeys(mid for box in boxes for mid in box.message_ids))
    receipts = []
    for record in service.source.read_message_ids(source_ids):
        stamp = instant(record.timestamp).astimezone(ZoneInfo(TIMEZONE))
        if (record.session_id == session_id and record.event_type == 'tool_event'
                and stamp.date().isoformat() == day and (stamp.hour, stamp.minute) == (int(clock[1]), int(clock[2]))):
            text = _receipt(record.content)
            if text and service.semantic_index.score(question, [text])[0] >= .40:
                receipts.append(Material('original', record.message_id, f'{day} {stamp:%H:%M} · {text}',
                                         (record.message_id,), ()))
    receipt_ids = {item.key for item in receipts}
    remaining = [box for box in boxes if not receipt_ids.issuperset(box.message_ids)]
    return (receipts + remaining)[:min(6, limit)]
