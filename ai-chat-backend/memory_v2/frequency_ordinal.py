"""Find a recorded behavior day by ordinal, or its ordinal by a dated reference."""
from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
from zoneinfo import ZoneInfo

from habit_radar.formal_frequency import behavior_label, formal_evidence
from habit_radar.frequency import occurrence_days
from time_utils import TIMEZONE
from .behavior_evidence import FORMAL_VERSION
from .conversation_source import digest_text
from .formal_box_view import load_day_events
from .material_readers import Material
from .recall_occurrence import occurrence_terms
from .recall_routing import route_recall_query
from .source_time import instant


def ordinal_request(text):
    numbers = set(occurrence_terms(text))
    if re.search(r'第几[次回遍轮]', text) and not numbers:
        return 'reverse', 0
    if len(numbers) == 1 and re.search(r'怎么|怎样|哪|什么|原话|还记得|[？?]', text):
        return 'forward', int(numbers.pop()[1:-1])
    return None


def _catalog(paths, today):
    # This superset may include superseded boxes. Only a validated published
    # day below can contribute an occurrence, an ordinal, or words for K.
    labels = defaultdict(set)
    for path in paths:
        path = Path(path).resolve()
        if not path.is_file():
            continue
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            for day, actor, behavior in db.execute("""
                SELECT DISTINCT e.active_date, b.value ->> '$.subject_id', b.value ->> '$.behavior'
                FROM events e, json_each(e.attributes_json, '$.behavior_evidence') b
                WHERE e.active_date < ? AND e.attributes_json ->> '$.behavior_evidence_version' = ?
                AND b.value ->> '$.temporal_status' = 'occurred'""", (today, FORMAL_VERSION)):
                if behavior and actor in ('human', 'k'):
                    labels[actor, behavior_label(behavior)].add(day)
    return labels


def _topic(text, catalog, actor=''):
    # Allow the object pronoun between verb and complement ("催我睡").
    # A behavior label is deliberately short, so exact substring matching made
    # a broad "提醒" outrank the more specific "催睡".  Compare the action
    # and its object as a small semantic family before falling back to labels.
    words = re.sub(r'[你我](?:们)?', '', text)
    hits = {pair for pair in catalog if (not actor or pair[0] == actor)
            and len(pair[1]) >= 2 and (pair[1] in text or pair[1] in words)}
    action, obj = _prompt_object(words)
    if action and obj:
        semantic = {pair for pair in catalog if (not actor or pair[0] == actor)
                    and _behavior_object(pair[1]) == obj}
        # The formal behavior directory is the authority for ordinals.  If it
        # has no matching object, leave this to ordinary event/original recall
        # rather than numbering every generic “提醒”.
        if not semantic:
            return set()
        hits = semantic
    return {p for p in hits if not any(p[1] != q[1] and p[1] in q[1] for q in hits)}


_PROMPT = re.compile(r'(?P<action>催|提醒|叫|劝|叮嘱|督促)(?:我|你|他|她|咱们|我们)?(?:去|要|该|得|一下)?'
                     r'(?P<object>[^，。！？?!\s]{1,12})')
_PROMPT_SUFFIX = re.compile(r'(?:时|的时候|是怎么|是怎样|怎么|怎样|算是第几|算第几|排第几|是第几|第几|说|原话|来着|吗|呀|呢).*')


def _normalize_object(value):
    value = _PROMPT_SUFFIX.sub('', value)
    value = re.sub(r'(?:的事|这事|的事情)$', '', value).strip('的了过着')
    # “催睡” is the existing formal vocabulary; only the two ordinary names
    # for that exact behavior converge.  午休 and 泛休息 remain their own
    # formal objects, rather than being folded into the nightly behavior.
    return '睡' if value in {'睡', '睡觉'} else value


def _prompt_object(text):
    match = _PROMPT.search(text)
    if not match:
        return '', ''
    return match['action'], _normalize_object(match['object'])


def _behavior_object(label):
    match = re.match(r'(?:催|提醒|叫|劝|叮嘱|督促)(.+)', label)
    return _normalize_object(match[1]) if match else ''


def _actor(text):
    # In an ordinal question "你是怎么催我的" and "我是怎么催你的"
    # differ only in the actor. For two independent clauses, leave it open.
    persons = re.findall(r'([你我])(?:当时|又|曾经|以前|是|怎么|怎样|在|有|做|说|催)', text)
    if not persons:
        persons = re.findall(r'([你我])(?=[^\s，。？！]{1,5}[我你])', text)
    return {'你': 'k', '我': 'human'}.get(persons[0], '') if len(set(persons)) == 1 else ''


def ordinal_followup(text):
    return bool(re.fullmatch(r'\s*(?:那|这|当)?(?:一?次|回|天|晚)?(?:算是|已经是|算|是)?第几[次回遍轮][了呀啊呢嘛吗啦？?。~～\s]*', text))


def _refers_back(text, label, direction):
    # An omitted complement ("怎么催我的") can inherit the topic.
    # A newly named complement ("怎么催我去工坊的") supplies its own topic.
    if direction == 'reverse':
        return ordinal_followup(text)
    return any(re.search(re.escape(label[:i]) + r'[了过着]?[我你]?(?:的|来着|呀|啊|呢|啦|吗)*[？?。！!~～\s]*$', text)
               for i in range(1, len(label) + 1))


def _context_topic(recent, catalog, actor, text, direction):
    for row in reversed(recent[-2:]):
        speaker_actor = _actor(row.content)
        if row.role == 'assistant':
            speaker_actor = {'k': 'human', 'human': 'k'}.get(speaker_actor, '')
        hits = _topic(row.content, catalog, actor or speaker_actor)
        if hits:
            matched = {p for p in hits if _refers_back(text, p[1], direction)}
            if matched:
                return matched
            break
    return set()


def _reference_from_quote(text, anchor, chat, excluded, topic):
    from behavior_scheduler.recall_original import _quoted, _read_originals
    terms = _quoted(text)
    if not anchor or len(terms) != 1:
        return '', set(), ''
    term, = terms
    hits = _read_originals(anchor.session_id, anchor.message_id, terms,
        role='assistant' if topic[0] == 'k' else 'user', db_path=chat.db_path,
        excluded_ids=excluded, limit=2)
    if len(hits) != 1:
        return '', set(), term
    rows = chat.read_message_ids((hits[0][0],))
    return (rows[0].active_date, {rows[0].message_id}, term) if rows else ('', set(), term)


_PREFIX = 'occurrence-day/'


def _previous_selection(recent, session):
    from .trace_store import default_trace_db_path, get_default_trace_store, trace_enabled
    if (not recent or recent[-1].role != 'assistant' or not trace_enabled()
            or not default_trace_db_path().is_file()):
        return None
    trace = get_default_trace_store().get_by_assistant_message(recent[-1].message_id)
    if not trace or trace['session_id'] != session or not trace['finalized_at']:
        return None
    expected = trace['expected_projection_text']
    if not expected or expected not in trace['actual_injected_text']:
        return None
    choices = [r for r in trace['candidates'] if r.get('decision') == 'selected'
               and r.get('source_layer') == 'frequency' and str(r.get('document_id')).startswith(_PREFIX)]
    if len(choices) != 1:
        return None
    entry = choices[0]
    values = json.loads(entry['document_id'][len(_PREFIX):])
    if not isinstance(values, list) or len(values) != 5 or not all(isinstance(x, str) for x in values):
        return None
    return (*values, set(entry.get('source_message_ids', ())))


def _passage(item, event, row):
    if (not item.quote or row.role != {'k': 'assistant', 'human': 'user'}[item.subject_id]
            or digest_text(row.content) != item.source_content_digest or item.quote not in row.content):
        return ''
    if not event.attributes.get('source_parts_version'):
        return item.quote[:300]
    parts = sorted((p for p in event.attributes.get('owned_source_parts', ())
                    if p['source_message_id'] == row.message_id), key=lambda p: p['span_start'])
    segments = []
    for part in parts:
        a, b = part['span_start'], part['span_end']
        if not 0 <= a < b <= len(row.content) or digest_text(row.content[a:b]) != part['span_digest']:
            return ''
        if segments and segments[-1][1] == a:
            segments[-1] = segments[-1][0], b
        else:
            segments.append((a, b))
    start, end = item.span_start, item.span_end
    if start is None or end is None or item.quote not in row.content[start:end]:
        return ''
    for a, b in segments:
        if a <= start < end <= b:
            # Start at the sentence carrying the cited clause. The following
            # sentence often completes a short address such as "人类伙伴，".
            breaks = list(re.finditer(r'[。！？!?\n]+', row.content[a:start]))
            left = a + breaks[-1].end() if breaks else a
            right = re.search(r'[。！？!?]+[”」』]?|\n', row.content[end:b])
            right = end + right.end() if right else b
            if right - left < 12 and right < b:
                following = re.search(r'[。！？!?]+[”」』]?|\n', row.content[right:b])
                right = right + following.end() if following else b
            left = max(left, start - 80)
            return row.content[left:min(right, left + 300)].strip()
    return ''


def read_ordinal(service, query, request, recent, reference_date, anchor, today, before):
    direction, number = request
    if direction == 'forward' and not number:
        return None
    explicit = route_recall_query(query.text, reference_date=reference_date)
    if direction == 'forward' and explicit.date_from and explicit.date_from == explicit.date_to:
        return None  # A single day's own second action belongs to episode retrieval.
    session = anchor.session_id if anchor else ''
    recent = [r for r in recent if r.role in ('user', 'assistant') and r.source_kind == 'chat'
              and (not session or r.session_id == session)]
    previous = _previous_selection(recent, session) if direction == 'reverse' and session else None
    catalog = _catalog(service.memory_paths, today)
    actor = _actor(query.text)
    topics = _topic(query.text, catalog, actor)
    reference = query.text
    for expression in explicit.time_expressions:
        reference = reference.replace(expression, '')
    prior = next((r for r in reversed(recent) if r.role == 'user'), None)
    if not topics:
        topics = _context_topic(recent, catalog, actor, reference, direction)
    if (not topics and previous and (not actor or previous[0] == actor)
            and _refers_back(reference, previous[1], direction)):
        topics = {tuple(previous[:2])}
    if len(topics) != 1:
        return None
    topic, = topics
    if previous and tuple(previous[:2]) != topic:
        previous = None
    start, end, target = '', '', ''
    if explicit.date_from and explicit.date_from != explicit.date_to:
        start, end = explicit.date_from, explicit.date_to
    elif direction == 'reverse':
        target = explicit.date_from
    prior_date = route_recall_query(prior.content, reference_date=reference_date) if prior else None
    if not start and prior_date and prior_date.date_from != prior_date.date_to:
        start, end = prior_date.date_from, prior_date.date_to
    excluded = set(query.exclude_message_ids)
    referents, quoted = set(), ''
    if direction == 'reverse' and anchor:
        from behavior_scheduler.recall_original import _quoted
        reference = query.text if _quoted(query.text) else (prior.content if prior and not target else '')
        quote_day, referents, quoted = _reference_from_quote(reference, anchor, service.source.chat, excluded, topic)
        if quoted and (not quote_day or target and target != quote_day):
            return None
        target = target or quote_day
    if previous:
        if not start:
            start, end = previous[2:4]
        target = target or previous[4]
    if direction == 'reverse' and not target:
        for row in reversed(recent[-2:]):
            mentioned = _topic(row.content, catalog)
            if mentioned and topic not in mentioned:
                break
            hint = route_recall_query(row.content, reference_date=reference_date)
            if hint.date_from and hint.date_from == hint.date_to:
                target = hint.date_from
                break
    if direction == 'reverse' and not target:
        return None
    seen = set()
    index = 0
    for day in sorted(catalog.get(topic, ())):
        if (start and day < start or end and day > end or target and day > target
                or day in query.exclude_active_dates):
            continue
        events = load_day_events(service.source.chat, day, service.memory_paths)
        if not events:
            continue
        by_event = {e.event_id: e for e in events}
        eligible = {s.message_id for e in events for s in e.sources if s.message_id not in excluded
                    and (not session or s.session_id == session) and instant(s.source_ts) < before}
        rows = [r for r in formal_evidence(service.source.chat, events) if (r.subject_id, r.pattern_key) == topic
                and r.source_message_id in eligible and r.occurrence_key not in seen]
        entries = occurrence_days(rows).get(day, ())
        if not entries:
            continue
        instances = {r.occurrence_key for r in entries}
        seen.update(instances)
        index += 1
        if direction == 'reverse' and day != target or direction == 'forward' and index != number:
            continue
        ids = {r.source_message_id for r in entries}
        if previous and not explicit.date_from and not referents and day == previous[4] and not previous[5].intersection(ids):
            return None
        messages = {r.message_id: r for r in service.source.chat.read_message_ids(sorted(ids))}
        witnessed = {}
        for entry in entries:
            mid = entry.source_message_id
            row = messages.get(mid)
            if row is not None and row.active_date == day and mid not in witnessed:
                passage = _passage(entry, by_event[entry.discussion_key], row)
                if passage:
                    witnessed[mid] = (instant(row.timestamp), mid, entry.discussion_key, passage)
        if referents and not any(mid in referents and quoted in entry[3] for mid, entry in witnessed.items()):
            return None
        quotes = sorted(witnessed.values(), key=lambda q: (bool(referents and q[1] not in referents), q[0], q[1]))
        who = 'K' if topic[0] == 'k' else '人类伙伴'
        scope = f'{start} 至 {end}，' if start else ''
        text = f'{scope}按有记录的活跃日算，{day} 是{who}第{index}次{topic[1]}。'
        if len(instances) > 1:
            text += f'这一天有多次{topic[1]}，合计一个活跃日。'
        for stamp, _, _, words in quotes[:3]:
            text += f'\n{stamp.astimezone(ZoneInfo(TIMEZONE)):%m-%d %H:%M} {who}：“{words}”'
        selected = quotes[:3]
        return Material('frequency', _PREFIX + json.dumps([*topic, start, end, day], ensure_ascii=False),
                        text, tuple(q[1] for q in selected) or tuple(sorted(ids)),
                        tuple(dict.fromkeys(q[2] for q in selected)) or tuple(sorted({r.discussion_key for r in entries})))
    return None
