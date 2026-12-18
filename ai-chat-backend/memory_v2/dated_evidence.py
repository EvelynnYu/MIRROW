"""Read a source-backed answer inside one named day's formal boxes."""
from collections import defaultdict
import re

from behavior_scheduler.bookshelf_search import sanitize_archive_text
from .conversation_source import digest_text
from .material_readers import Material
from .material_routing import dated_comparison, question_parts
from .recall import EventRecallIndex, _query_terms, _term_matches
from .recall_evidence import _context_time_label
from .source_time import instant


def _owned_passages(doc, rows, before, session):
    """Join adjacent, still-identical slices of one source, preserving gaps."""
    parts = defaultdict(list)
    for p in doc.owned_source_parts:
        parts[p.message_id].append(p)
    for mid, spans in parts.items():
        row = rows.get(mid)
        if (row is None or row.session_id != session or row.active_date != doc.active_date_from
                or instant(row.timestamp) >= before):
            continue
        if any(not isinstance(p.span_start, int) or not isinstance(p.span_end, int) for p in spans):
            continue
        spans = sorted(spans, key=lambda p: (p.span_start, p.span_end))
        segments = []
        for p in spans:
            start, end = p.span_start, p.span_end
            if not (0 <= start < end <= len(row.content)
                    and digest_text(row.content[start:end]) == p.span_digest):
                break
            if segments and segments[-1][1] == start:
                segments[-1] = segments[-1][0], end
            else:
                segments.append((start, end))
        else:
            for start, end in segments:
                yield row, start, row.content[start:end]


def _matches(text, terms):
    return any(_term_matches(term, text) for term in terms)


def _receipt(text):
    # The frozen tool projection can end with an inventory of unrelated tasks.
    # Keep the operation and its first result sentence, including failure.
    if not text.startswith('[工具事件]'):
        return ''
    body = text.removeprefix('[工具事件]').strip()
    lead, sep, result = body.partition('回执：')
    if sep:
        body = lead + sep + re.split(r'(?<=[。！？])|当前任务[:：]', result, maxsplit=1)[0].strip()
    return sanitize_archive_text(body, limit=320)


def _same_action(receipt, focus):
    action = receipt.partition('回执：')[0].split('行动：')[-1]
    titles = re.findall('「([^」]+)」', action)
    if titles:
        return any(_matches(focus, _query_terms(re.split('[:：]', title)[0])) for title in titles)
    # A shared verb alone (e.g. changing a boat ticket vs a train ticket)
    # does not identify the requested action.
    terms = sorted(_query_terms(focus), key=len, reverse=True)
    for term in terms:
        if _term_matches(term, action):
            remaining = action.casefold().replace(term, ' ')
            if any(other not in term and _term_matches(other, remaining) for other in terms):
                return True
    return False


def dated_evidence(service, query, day, lane, projection, material, before, session, *, parts=()):
    """A located exchange can supply its receipt; a compound question can
    identify one speaker's answer when a mixed-topic summary scored poorly."""
    question = query.comparison_text or dated_comparison(query.text, before.date())[0]
    clauses = parts or question_parts(question)
    if not clauses or '#' in question:
        return None
    terms = [_query_terms(c) for c in clauses]
    anchors = set(projection.rendered_anchor_message_ids)
    anchors.update(mid for m in material if m.layer == 'original' for mid in m.message_ids)
    if lane == 'original':
        if not anchors:
            return None
        focus = clauses[-1]
        intent = service.semantic_index.score(focus, [
            '你当时做成了吗，实际执行是什么结果？', '你给那件事安排的具体时间是什么时候？',
            '把你当时说的那句原话给我看看。', '我当时对你说了什么？'])
        if max(intent[:2]) <= max(intent[2:]):
            return None
    elif len(clauses) < 2 or not query.date_from or query.date_from != query.date_to:
        return None
    docs = [d for d in service.index.load_documents()
            if d.source_layer == 'event' and len(d.event_ids) == 1 and d.owned_source_parts
            and d.active_date_from == d.active_date_to == day and EventRecallIndex._matches_filters(d, query)]
    if lane == 'original':
        owners = defaultdict(list)
        for doc in docs:
            for mid in anchors.intersection(p.message_id for p in doc.owned_source_parts):
                owners[mid].append(doc)
        unique = {v[0].document_id for v in owners.values() if len(v) == 1}
        docs = [d for d in docs if d.document_id in unique]
    else:
        docs = [d for d in docs if all(_matches(d.semantic_text, t) for t in terms)]
        # A common pair of phrases does not identify an episode.
        if len(docs) > 4:
            return None
    if not docs:
        return None
    ids = tuple(dict.fromkeys(mid for d in docs for mid in d.source_message_ids))
    rows = {r.message_id: r for r in service.source.read_message_ids(ids)}
    candidates = []
    for doc in docs:
        passages = list(_owned_passages(doc, rows, before, session))
        if lane == 'original' and not any(row.message_id in anchors and len(owners[row.message_id]) == 1
                                           for row, _, _ in passages):
            continue
        for row, start, passage in passages:
            if row.source_kind != 'chat':
                continue
            if lane == 'original':
                if row.role != 'event' or row.event_type != 'tool_event' or start:
                    continue
                text = _receipt(passage)
                if text and text == _receipt(row.content) and _same_action(text, clauses[-1]):
                    candidates.append((doc, row, text))
            elif row.role in ('user', 'assistant'):
                for line in passage.splitlines():
                    text = sanitize_archive_text(line, limit=400)
                    if text and not text.endswith(('?', '？')) and all(_matches(text, t) for t in terms):
                        candidates.append((doc, row, text))
    if not candidates:
        return None
    scores = service.semantic_index.score_dialogue(clauses[-1] if lane == 'original' else question,
                                                  [t for _, _, t in candidates])
    ranked = sorted(zip(scores, candidates, strict=True), key=lambda item: -item[0])
    score, (doc, row, text) = ranked[0]
    if score < (.55 if lane == 'original' else .48):
        return None
    if any(s >= score - .025 and t != text for s, (_, _, t) in ranked[1:]):
        return None
    if lane == 'event' and set(doc.event_ids).intersection(projection.rendered_event_ids):
        return None
    if text in projection.text or any(text in m.text for m in material):
        return None
    who = '执行记录' if lane == 'original' else ('人类伙伴（原话）' if row.role == 'user' else 'K（原话）')
    return Material('original', row.message_id, f'{_context_time_label(row.timestamp)} {who}\n{text}',
                    (row.message_id,), doc.event_ids)

