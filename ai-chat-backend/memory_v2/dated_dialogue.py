"""Resolve a date in the clause that recalls an episode or a spoken phrase."""
from collections import Counter
from dataclasses import dataclass, replace
from itertools import chain
import re
from zoneinfo import ZoneInfo

from time_utils import TIMEZONE
from .dated_evidence import _owned_passages
from .material_readers import Material
from .material_routing import DAY_PERIODS, dated_comparison
from .recall import EventRecallIndex, _term_matches
from .recall_evidence import _context_time_label
from .recall_routing import route_recall_query
from .source_validation import SourceChanged, nodes_and_proofs, validate_sources
from .source_time import instant


_CLAUSES = re.compile(r'(?:“[^”]*”|「[^」]*」|"[^"]*"|[^，,。！？!?；;\n])+[？?]?')
_QUOTES = re.compile(r'“([^”]+)”|「([^」]+)」|"([^"]+)"')
_ADDRESS = re.compile(r'(?:一口一个|(?:叫|喊|称呼)(?:我|你)(?:为|作)?)[“「"]?([\w· -]{1,32})')
_SPEAKER = re.compile(r'([我你])(?:那时|当时|之前|昨天|一直|明明|还|就|也|又|曾经|都)*'
                      r'(?:一口一个|(?:跟我|跟你|和我|和你)?(?:说|讲|提)|叫|喊|称呼)')
_NOW = ('今天怎么安排，接下来做什么好？', '我现在想请你推荐或解释另一件事。')
_PAST = ('还记得当时的事情，那一次我们一起经历过。', '你当时明明这样做过，现在却说不记得了。')
_BACKGROUND = ('我只是说说近况。', '当时我在回想更早以前的往事。')


@dataclass(frozen=True)
class DatedFocus:
    day: str
    clause: str
    hours: tuple = ()
    term: str = ''
    role: str = ''
    present: bool = False
    literal: bool = False


def dated_focus(text, reference_date, scorer):
    """Only bind an explicit past day supplied by this turn."""
    clauses = [m[0].strip() for m in _CLAUSES.finditer(text) if m[0].strip()]
    dated = []
    for i, clause in enumerate(clauses):
        date_text = _QUOTES.sub('', clause)
        hint = route_recall_query(date_text, reference_date=reference_date)
        if hint.date_from and hint.date_from == hint.date_to and hint.date_to < reference_date.isoformat():
            dated.append((i, clause, hint))
    if len(dated) != 1:
        return None
    i, clause, hint = dated[0]
    if i < len(clauses) - 1 and not clause.endswith(('?', '？')):
        tail = clauses[-1]
        current = route_recall_query(tail, reference_date=reference_date)
        if current.date_from == reference_date.isoformat() or re.search(r'现在|今晚|今早', tail):
            scores = scorer.score(tail, [*_NOW, *_PAST])
            if max(scores[:2]) >= max(.35, max(scores[2:]) + .065):
                return DatedFocus(hint.date_from, clause, present=True)
    if clause.endswith(('?', '？')):
        return None  # Existing date-qualified question readers own this case.
    words = dated_comparison(clause, reference_date)[0].strip('？? ')
    hours = [tuple(h) for pattern, h in DAY_PERIODS if re.search(pattern, clause)]
    if re.search(r'昨晚|昨夜|昨天晚上|昨日晚上|前晚|前夜', clause):
        hours = [(*range(18, 24), *range(0, 5))]
    period = hours[0] if len(hours) == 1 else ()
    address = _ADDRESS.search(words)
    quote = _QUOTES.search(words)
    term = quote[quote.lastindex] if quote else (address[1].strip() if address else '')
    speaker = _SPEAKER.search(_QUOTES.sub('', words))
    if not term or not (address or speaker):
        scores = scorer.score(clause, [*_PAST, *_BACKGROUND])
        if max(scores[:2]) < max(.50, max(scores[2:]) + .025):
            return None
        return DatedFocus(hint.date_from, clause, period)
    if speaker:
        role = 'assistant' if speaker[1] == '你' else 'user'
    elif address and re.fullmatch(r'(?:晚上|夜里|早上|上午|下午|中午|那时|当时|明明|一直|还|就|又|都|也|\s)*',
                                  words[:address.start()]):
        # An omitted subject is common in a reply. Compare both readings with
        # the actual phrase; a tie supplies no speaker-specific quotation.
        other, own = scorer.score_dialogue(clause, [
            f'那天你一直用{term}称呼我', f'当时我管你叫{term}'])
        role = ('assistant' if other > own else 'user') if abs(other - own) >= .025 else ''
    else:
        role = ''
    # An unquoted complement of 叫我 can also be a request to do something.
    # Its wording helps locate an original, but a paraphrased box remains valid.
    literal = bool(quote or (address and address[0].startswith(('一口一个', '称呼'))))
    return DatedFocus(hint.date_from, clause, period, term, role, literal=literal)


def spoken_source(service, query, focus, before, session):
    """Find an owned original in the same session, day and speaker's voice."""
    if not focus.term or not focus.role:
        return None
    is_night = bool(focus.hours and 0 in focus.hours and 23 in focus.hours)
    scope = replace(query, date_basis='active_date' if is_night else 'calendar_date',
                    use_event_dates=False, date_from=focus.day, date_to=focus.day)
    docs = [d for d in service.index.load_documents() if d.source_layer == 'event'
            and len(d.event_ids) == 1 and EventRecallIndex._matches_filters(d, scope)]
    owners = Counter(mid for doc in docs for mid in set(doc.source_message_ids))
    rows = {r.message_id: r for r in service.source.read_message_ids(tuple(owners))}
    options = []
    for doc in docs:
        if doc.owned_source_parts is None:
            # A legacy whole-message anchor is usable only with a single owner.
            spans = tuple(a for a in doc.source_anchors if a.span_start is not None)
            bounded = {a.message_id for a in spans}
            whole = ((row, 0, row.content) for mid in doc.source_message_ids if mid not in bounded
                     and owners[mid] == 1 and (row := rows.get(mid)) and row.session_id == session
                     and instant(row.timestamp) < before)
            passages = chain(_owned_passages(replace(doc, owned_source_parts=spans), rows, before, session), whole)
        else:
            passages = _owned_passages(doc, rows, before, session)
        for row, _, passage in passages:
            if row.role != focus.role or row.source_kind != 'chat':
                continue
            if is_night:
                from .material_routing import matches_active_period
                if (getattr(row, 'active_date', '') or focus.day) != focus.day or not matches_active_period(
                        row.timestamp, focus.day, focus.hours):
                    continue
            else:
                local = instant(row.timestamp).astimezone(ZoneInfo(TIMEZONE))
                if local.date().isoformat() != focus.day or (focus.hours and local.hour not in focus.hours):
                    continue
            for part in re.finditer(r'[^，,。！？!?；;\n]+', passage):
                piece = part[0].strip()
                if (len(piece) > 160 or focus.term.casefold() not in piece.casefold()
                        or not _term_matches(focus.term, piece)):
                    continue
                # Quoting the other speaker is evidence of a retelling.
                prefix = piece.casefold().partition(focus.term.casefold())[0]
                if _QUOTES.search(piece) or re.search(r'(?:喊|说|叫|讲|写|复述|转述|学你).{0,12}$', prefix):
                    continue
                previous = passage[max(0, part.start() - 60):part.start()]
                if re.search(r'(?:说|喊|讲|写)(?:过|道|的是)?[：:，,]\s*$', previous):
                    continue
                if piece == focus.term:
                    lead = re.search(r'[^，,。！？!?；;\n]{1,45}[，,]\s*$', previous)
                    if lead:
                        piece = lead[0] + part[0]
                options.append((doc, row, piece))
    if not options:
        return None
    scorer = service.semantic_index
    boxes = {doc.document_id: doc.semantic_text for doc, _, _ in options}
    box_scores = dict(zip(boxes, scorer.score(focus.clause, list(boxes.values())), strict=True))
    words = scorer.score_dialogue(focus.clause, [piece for _, _, piece in options])
    winner = max(range(len(options)), key=lambda i: (words[i] + box_scores[options[i][0].document_id]) / 2)
    doc, row, piece = options[winner]
    try:
        _, proofs = nodes_and_proofs(service, doc)
        validate_sources(service, doc, proofs)
    except SourceChanged:
        return None
    who = 'K' if row.role == 'assistant' else '人类伙伴'
    source = Material('original', row.message_id, f'{_context_time_label(row.timestamp)} {who}当时说：「{piece}」',
                      (row.message_id,), doc.event_ids)
    return doc.document_id, source
