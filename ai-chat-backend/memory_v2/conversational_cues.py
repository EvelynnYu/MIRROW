"""Resolve a bare call or a recollected exchange from the speakers' own words."""
from collections import Counter
from dataclasses import dataclass, replace
import re
import unicodedata

from .dated_evidence import _owned_passages
from .recall import EventRecallIndex
from .source_time import instant
from .source_validation import nodes_and_proofs, validate_sources

_BARE = re.compile(r'[\w·]{1,24}')
_CALL_MARKS = ' \t\r\n！!？?。~～，,、'
_OCCASION = re.compile(r'(?:上|那|前)一?[次回](?P<scene>[^。！？!?；;…\n]{5,90})')
_GENERIC_ACTORS = frozenset(('他们', '她们', '它们', '别人', '人家'))
_CLOSING_MARKERS = ('先这样', '回头聊', '明天见', '拜拜', '晚安', '睡啦')
_COURTESY_PREFIX = re.compile(r'(?:好[吧啦的呀哦]?|行[吧啦]?|嗯+|那就?|先|早点(?:睡|休息)|你也|我也|我们)*')


@dataclass(frozen=True)
class Address:
    word: str
    repeated: bool


def _social_words(text):
    return ''.join(ch for ch in text if not ch.isspace() and not unicodedata.category(ch).startswith(('P', 'S')))


def closing_marker(text):
    """Return the actual social-ending anchor, if this turn is only a close."""
    clean = _social_words(text)
    return next((marker for marker in _CLOSING_MARKERS if clean.endswith(marker)
                 and _COURTESY_PREFIX.fullmatch(clean[:-len(marker)])), '')


def conversational_closing(text):
    """A short social close is not a request to reopen every old episode."""
    return bool(closing_marker(text))


def closing_memories(source, anchor, text, excluded, limit):
    """Offer a couple of short, genuinely similar closes without an event chain."""
    from behavior_scheduler.bookshelf_search import sanitize_archive_text
    from .material_readers import Material
    marker = closing_marker(text)
    cutoff = instant(anchor.timestamp)
    seen_days = set()
    items = []
    with source._connect() as db:
        rows = db.execute(
            "SELECT message_id,content,active_date,timestamp FROM conversation_messages "
            "WHERE session_id=? AND active_date<? AND role='user' "
            "ORDER BY active_date DESC,timestamp DESC,id DESC LIMIT 240",
            (anchor.session_id, anchor.active_date))
        for mid, content, day, timestamp in rows:
            if mid in excluded or day in seen_days or instant(timestamp) >= cutoff:
                continue
            if closing_marker(content) != marker:
                continue
            text = sanitize_archive_text(content, limit=100)
            if not text:
                continue
            items.append(Material('original', mid, f'{day} 人类伙伴当时说「{text}」', (mid,)))
            seen_days.add(day)
            if len(items) >= min(limit, 2):
                break
    return items


def familiar_address(source, anchor, text, recent):
    """Identify a participant name or a word the speaker regularly addresses AI with."""
    from .recall_query import DIALOGUE_NAMES
    bare = text.strip(_CALL_MARKS).casefold()
    repeat = re.fullmatch(r'([\w·]{2,12}?)(?:[，,！!~～、\s]*\1)+', bare)
    word = repeat[1] if repeat else bare
    if not _BARE.fullmatch(word) or not word.isalnum():
        return None
    if recent and recent[-1].role == 'assistant':
        questions = re.findall(r'[^。！？!?\n]+[？?]', recent[-1].content.casefold())
        for question in questions:
            for fragment in re.split('[，,；;]', question):
                named = fragment.strip(_CALL_MARKS)
                if word in named and named != word:
                    return None
    cue = Address(word, bool(repeat))
    if word in {name.casefold() for name in DIALOGUE_NAMES.values()}:
        return cue
    if not 2 <= len(word) <= 5:
        return None
    address = re.compile(r'^(?:' + re.escape(word) + r')+[，,！!~～。\s]+你', re.I)
    days = set()
    with source._connect() as db:
        for day, opening in db.execute(
                "SELECT active_date,substr(content,1,40) FROM conversation_messages "
                "WHERE session_id=? AND active_date<? AND role='user' AND content LIKE ?",
                (anchor.session_id, anchor.active_date, word + '%')):
            if address.match(opening):
                days.add(day)
                if len(days) >= 3:
                    return cue
    return None


def address_memories(source, anchor, cue, excluded, limit):
    """Use a prior call in the speaker's own words and what she actually went on to say."""
    from behavior_scheduler.bookshelf_search import sanitize_archive_text
    from .material_readers import Material
    word = re.escape(cue.word)
    marks = '[' + re.escape(_CALL_MARKS) + ']*'
    opening = re.compile(r'^' + word + '(?:' + marks + word + ')+'
                         if cue.repeated else r'^' + word + r'(?=[，,！!~～。\s]|$)', re.I)
    # Keep one standalone call with its immediate sequel and one call with the
    # sequel in the same message. Both must be on different days.
    cases = {}
    cutoff = instant(anchor.timestamp)
    seen_days, seen_text = set(), set()
    with source._connect() as db:
        rows = db.execute(
            "SELECT message_id,content,active_date,timestamp FROM conversation_messages "
            "WHERE session_id=? AND active_date<? AND role='user' AND content LIKE ? "
            "ORDER BY active_date DESC,timestamp DESC,id DESC",
            (anchor.session_id, anchor.active_date, cue.word + '%'))
        for mid, raw, day, timestamp in rows:
            match = opening.match(raw)
            if not match or mid in excluded or day in seen_days:
                continue
            rest = raw[match.end():].strip(_CALL_MARKS)
            separate = not rest
            if separate in cases or instant(timestamp) >= cutoff:
                continue
            mids = (mid,)
            if separate:
                turns = source.read_message_neighborhood(mid, before=0, after=1, roles=('user',))
                if len(turns) != 2 or turns[0].message_id != mid:
                    continue
                next_turn = turns[1]
                gap = (instant(next_turn.timestamp) - instant(timestamp)).total_seconds()
                if (next_turn.message_id in excluded or next_turn.session_id != anchor.session_id
                        or next_turn.active_date != day or not 0 <= gap <= 15 * 60
                        or instant(next_turn.timestamp) >= cutoff):
                    continue
                rest = next_turn.content.strip()
                mids += (next_turn.message_id,)
            if len(rest.strip(_CALL_MARKS)) < 4 or opening.fullmatch(rest.strip(_CALL_MARKS)):
                continue
            detail = sanitize_archive_text(rest, limit=None)
            if not detail or detail in seen_text:
                continue
            quote = detail if separate else sanitize_archive_text(raw, limit=None)
            if len(quote) > 160:
                quote = quote[:159] + '…'
            if separate:
                call = sanitize_archive_text(raw, limit=40)
                body = f'{day} 人类伙伴喊「{call}」，接着她说「{quote}」'
            else:
                body = f'{day} 人类伙伴当时说「{quote}」'
            cases[separate] = Material('original', mid, body, mids)
            seen_days.add(day)
            seen_text.add(detail)
            if len(cases) >= min(limit, 2):
                break
    return list(cases.values())


def episode_clues(text):
    """Extract an actor and action plus an independent detail from one past clause."""
    match = _OCCASION.search(text)
    if not match:
        return None
    import jieba.posseg as pos
    clause = re.sub(r'[，,]\s*(?:你)?(?:还)?记得(?:吗|么|吧)?\s*$', '', match['scene']).removesuffix('的事')
    words = list(pos.cut(clause))
    for i, (actor, tag) in enumerate(words[:-1]):
        actor = actor.rstrip('就才又也都便')
        if len(actor) < 2 or actor in ('我们', '你们', '咱们') or not tag.startswith(('n', 'r', 'eng')):
            continue
        j = i + 1
        while j < len(words) and words[j].flag == 'd':
            j += 1
        if j == len(words):
            continue
        verb, tag = words[j]
        if not tag.startswith('v'):
            continue
        end = j + 1
        if end < len(words) and words[end].flag.startswith('u'):
            verb += words[end].word
            end += 1
        other = {w for w, t in words[:i] + words[end:] if len(w) >= 2 and t.startswith(('n', 'v', 'm', 'a', 'eng'))}
        if verb and other:
            return actor, verb, other
    return None


def locate_episode(service, query, clues, anchor):
    """Match an original and corroborate it in the same published box."""
    actor, action, detail = clues
    with service.source.chat._connect() as db:
        ids = {r[0] for r in db.execute(
            "SELECT message_id FROM conversation_messages WHERE session_id=? AND active_date<? "
            "AND role='user' AND instr(content,?)>0 AND instr(content,?)>0 LIMIT 33",
            (anchor.session_id, anchor.active_date, actor, action))}
    if not ids or len(ids) > 32:
        return ''
    all_boxes = [d for d in service.index.load_documents()
                 if d.source_layer == 'event' and len(d.event_ids) == 1]
    docs = [d for d in all_boxes if ids.intersection(d.source_message_ids)
            and EventRecallIndex._matches_filters(d, query)]
    if not docs or len(docs) > 32:
        return ''
    related = {mid for doc in docs for mid in doc.source_message_ids}
    ownership = Counter(mid for doc in all_boxes for mid in related.intersection(doc.source_message_ids))
    pattern = re.compile(re.escape(actor) + r'[就才又也都便]?' + re.escape(action))
    before = instant(anchor.timestamp)
    found = []
    for doc in docs:
        passages = _dialogue_passages(service, doc, ownership, before, anchor.session_id)
        if (any(r.message_id in ids and r.role == 'user' and pattern.search(s) for r, _, s in passages)
                and any(t in s for _, _, s in passages for t in detail)):
            found.append(doc)
    if len(found) != 1:
        return ''
    doc = found[0]
    _, proofs = nodes_and_proofs(service, doc)
    validate_sources(service, doc, proofs)
    return doc.document_id


def _dialogue_passages(service, doc, ownership, before, session):
    rows = {r.message_id: r for r in service.source.read_message_ids(doc.source_message_ids)
            if r.session_id == session and r.source_kind == 'chat' and instant(r.timestamp) < before}
    if doc.owned_source_parts is not None:
        return list(_owned_passages(doc, rows, before, session))
    bounded = [a for a in doc.source_anchors if a.span_start is not None]
    whole = set(doc.source_message_ids) - {a.message_id for a in bounded}
    passages = [(r, 0, r.content) for mid, r in rows.items() if mid in whole and ownership[mid] == 1]
    passages.extend(_owned_passages(replace(doc, owned_source_parts=bounded), rows, before, session))
    return passages


def related_scene_boxes(service, query, clues, anchor):
    """A retelling can use the summary's wording while its context lives in the actual exchange."""
    actor, action, other = clues
    empty = (), False
    if actor in _GENERIC_ACTORS:
        return empty
    verb = action.rstrip('了着过') or action
    boxes = [d for d in service.index.load_documents() if d.source_layer == 'event' and len(d.event_ids) == 1]
    candidates = [d for d in boxes if any(actor in s and verb in s for s in d.summaries)
                  and EventRecallIndex._matches_filters(d, query)]
    if not candidates or len(candidates) > 64:
        return empty
    related = {mid for d in candidates for mid in d.source_message_ids}
    ownership = Counter(mid for d in boxes for mid in related.intersection(d.source_message_ids))
    matches = []
    confirmed = False
    for d in candidates:
        passages = _dialogue_passages(service, d, ownership, instant(anchor.timestamp), anchor.session_id)
        details = {term for _, _, s in passages if actor in s for term in other if term in s}
        if details:
            matches.append(d)
            # Two words in separate parts of a long summary can describe unrelated acts.
            if any(actor in clause and any(term in clause for term in (verb, *details))
                   for text in d.summaries for clause in re.split(r'[，,。；;！？!?\n]', text)):
                confirmed = True
    # More than one occasion is still ambiguous. The regular event search handles it.
    if len(matches) > 3 or len({d.active_date_from for d in matches}) != 1:
        return empty
    for d in matches:
        _, proofs = nodes_and_proofs(service, d)
        validate_sources(service, d, proofs)
    # Keep companion boxes of this same day that also had the spoken detail.
    return tuple(d.document_id for d in matches), confirmed


def recalled_original(service, query, anchor, hits):
    """Compare rare words from a past question against prior spoken turns locally."""
    from behavior_scheduler.recall_original import _open_originals, _spoken_text
    from contextlib import closing
    from .continuation_content import content_terms
    from .material_readers import Material
    from .recall_admission import has_recall_support

    terms = sorted(content_terms(query.text), key=lambda t: (-len(t), t))[:6]
    if not terms:
        return None
    accepted = [h for h in hits if h.document.source_layer == 'event' and has_recall_support(h)]
    best = max((h.semantic_score or 0. for h in accepted), default=0.)
    if best >= .70:
        return None
    # Count terms on the speaker's own earlier turns. Common forms of address
    # drop out by frequency, without a hand-maintained list of nicknames.
    matches = {term: [] for term in terms}
    where = " OR ".join("instr(lower(content), ?) > 0" for _ in terms)
    with closing(_open_originals(service.source.db_path)) as db:
        for row in db.execute(
            "SELECT rowid,content,message_id,active_date FROM conversation_messages "
            "WHERE session_id=? AND role='user' AND active_date<? AND timestamp<? "
            f"AND ({where})", (anchor.session_id, anchor.active_date, anchor.timestamp, *terms)):
            if row['message_id'] in query.exclude_message_ids or row['active_date'] in query.exclude_active_dates:
                continue
            words = row['content'].casefold()
            for term, ids in matches.items():
                if len(ids) <= 12 and term in words:
                    ids.append(row[0])
        rare = {term: ids for term, ids in matches.items() if 0 < len(ids) <= 12}
        ids = Counter(i for values in rare.values() for i in values)
        if not ids:
            return None
        turns = []
        for i, _ in ids.most_common(16):
            row = db.execute("SELECT * FROM conversation_messages WHERE rowid=?", (i,)).fetchone()
            if instant(row['timestamp']) >= instant(anchor.timestamp):
                continue
            text = _spoken_text(row)
            if text and len(text) <= 500 and any(t in text.casefold() for t in rare):
                turns.append((row, text))
    if not turns:
        return None
    scores = service.semantic_index.score_dialogue(query.text, [s for _, s in turns])
    winner = max(range(len(turns)), key=scores.__getitem__)
    row, text = turns[winner]
    mid = row['message_id']
    if scores[winner] < max(.60, best + .025) or any(mid in h.document.source_message_ids for h in accepted):
        return None
    shared = tuple(t for t in rare if t in text.casefold())
    return Material('original', mid, f"{row['active_date']} 人类伙伴（原话）\n{text}", (mid,)), shared
