"""Find a spoken clock value in the episode identified by a time question."""
from collections import defaultdict
import re

from behavior_scheduler.bookshelf_search import sanitize_archive_text
from .conversation_source import digest_text
from .material_readers import Material
from .material_routing import dated_comparison
from .recall import EventRecallIndex
from .recall_evidence import _context_time_label
from .recall_excerpt import source_excerpt
from .source_reviews import reviewed_messages
from .source_time import instant


# The reader is for a clock value, rather than for every numerical question.
# It accepts natural endpoint wording ("后来设在什么时候"), while duration and
# date wording remain outside this grammar.
CLOCK_QUESTION = re.compile(
    r'^(?!.*(?:闹铃|闹钟).{0,12}(?:多长|多久|哪天|日期)).*?(?:'
    r'几点(?:钟)?|几时|什么时刻|哪个钟点|(?:设|定|改|叫|喊|闹铃|闹钟).{0,8}(?:什么时候|何时)|'
    r'(?:什么时候|何时).{0,8}(?:设|定|叫|喊|闹铃|闹钟)|'
    r'(?:最后|后来).{0,8}(?:设|定).{0,8}(?:闹铃|闹钟).{0,8}(?:时间|几时)|'
    r'(?:闹铃|闹钟).{0,12}(?:时间|几点|几时))'
)
_HOUR = r'(?:[01]?\d|2[0-3]|[一二两三四五六七八九十]{1,3})'
_CLOCK = re.compile(r'(?<!\d)(?:[01]?\d|2[0-3])[:：][0-5]\d(?!\d)|'
                    + _HOUR + r'点(?:半|多|整|[零一二三四五六七八九十\d]{1,3}分)?(?!点|儿|都)')


def _turns(service, doc, before):
    verified = reviewed_messages(service.source, doc)
    parts = defaultdict(list)
    formal = doc.owned_source_parts is not None
    for part in doc.owned_source_parts if formal else doc.source_anchors:
        parts[part.message_id].append(part)
    for row in service.source.read_message_ids(doc.source_message_ids):
        if (row.role not in ('assistant', 'user') or row.source_kind != 'chat'
                or row.active_date != doc.active_date_from or instant(row.timestamp) >= before):
            continue
        text = verified.get(row.message_id, row).content
        anchors = parts[row.message_id]
        if not formal and not any(p.span_start is not None for p in anchors):
            yield row, sanitize_archive_text(text, limit=None)
        else:
            for part in anchors:
                if part.span_start is None or part.span_end is None:
                    continue
                piece = text[part.span_start:part.span_end]
                if 0 <= part.span_start < part.span_end <= len(text) and digest_text(piece) == part.span_digest:
                    yield row, sanitize_archive_text(piece, limit=None)


def read_clock_answer(service, execution, before):
    """Use the scene clue to find the exchange, then check the value in speech."""
    query = execution.query
    dated = query.date_from and query.date_from == query.date_to
    if dated:
        docs = (d for d in service.index.load_documents()
                if d.active_date_from == d.active_date_to == query.date_from
                and EventRecallIndex._matches_filters(d, query))
    else:
        docs = (h.document for h in execution.result.hits[:3])
    choices = [d for d in docs if d.source_layer == 'event' and len(d.event_ids) == 1
               and d.active_date_from not in query.exclude_active_dates and _CLOCK.search(d.semantic_text)]
    if not choices:
        return None
    question = dated_comparison(query.text, before.date())[0] if dated else query.text
    clauses = re.split(r'[，,]', question)
    clue = clauses[0].strip()
    requested = clauses[-1].strip() if len(clauses[-1].strip()) >= 5 else question
    if len(clue) < 4:
        clue = question
    scorer = service.semantic_index
    scores = scorer.score(question, [d.semantic_text for d in choices])
    candidates = []
    for _, doc in sorted(zip(scores, choices), key=lambda item: -item[0])[:4]:
        clocks = set(_CLOCK.findall(doc.semantic_text))
        turns = list(_turns(service, doc, before))
        answers = []
        for row, text in turns:
            for sentence in re.split(r'(?<=[。！？!?])|\n', text):
                common = clocks.intersection(_CLOCK.findall(sentence))
                if common:
                    excerpt = source_excerpt(sentence.strip(), sorted(common), 400)[0]
                    if common.intersection(_CLOCK.findall(excerpt)):
                        answers.append((row, excerpt))
        if not answers:
            continue
        context_score = max(scorer.score_dialogue(clue, [t[:400] for _, t in turns]))
        answer_scores = scorer.score_dialogue(requested, [t for _, t in answers])
        for (row, excerpt), score in zip(answers, answer_scores, strict=True):
            if context_score >= (.42 if dated else .50) and score >= .42:
                candidates.append(((context_score + score) / 2, row, excerpt))
    if not candidates:
        return None
    _, row, excerpt = max(candidates, key=lambda item: item[0])
    who = '人类伙伴' if row.role == 'user' else 'K'
    return Material('original', row.message_id, f'{_context_time_label(row.timestamp)} {who}（原话）\n{excerpt}',
                    (row.message_id,))
