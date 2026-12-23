"""Ranking signals; stored meaningful terms supplement full-summary semantics."""
from functools import lru_cache
import re
from .recall import (
    _STOP_TERMS,
    _character_grams,
    _normalized,
    _term_matches,
    _word_coverage,
    _word_query_terms,
)

_REREAD_QUERY_RE = re.compile(r"日记|书签|收藏|重读|翻看|翻阅|回看|重温")
_SHORT_GREETING_STOP = frozenset({
    "早安", "晚安", "午安", "拜拜", "再见", "谢谢", "没事",
    "好的", "好呀", "行吧", "嗯嗯", "收到", "知道",
})


@lru_cache(maxsize=2048)
def _is_short_content_phrase(phrase: str) -> bool:
    """Return True when every segmented token in a short query is a lexical content word."""
    if not phrase or phrase in _STOP_TERMS or phrase in _SHORT_GREETING_STOP:
        return False
    import jieba.posseg as pseg

    pairs = [(word, tag) for word, tag in pseg.cut(phrase) if word.strip()]
    return bool(pairs) and all(
        tag.startswith(("n", "v", "a", "i", "l", "z", "j", "b")) or tag == "eng"
        for _, tag in pairs
    )


def _broad_overlap(query, hit) -> bool:
    """Permit passage semantic verification when character grams broadly overlap the hit."""
    from .recall_occurrence import normalize_occurrences

    grams = _character_grams(normalize_occurrences(query.text))
    seen = set().union(*(_character_grams(normalize_occurrences(f)) for f in hit.document.search_fields))
    return bool(grams) and len(grams & seen) / len(grams) >= .20


def subject_reading(result, query, source, scorer):
    """On a subject mention, introduce it before showing earlier searches for it."""
    import re
    from dataclasses import replace
    from .recall_admission import has_recall_support
    from .tool_source_projection import is_lookup_record

    term = query.text.strip(' \t\r\n!！?？。~～…')
    if not re.fullmatch(r'[\w·-]+(?: [\w·-]+){0,3}', term) or len(term) > 64:
        return result
    receipts = [h for h in result.hits if h.document.tool_receipts_only]
    facts = [h for h in result.hits if h.document.source_layer == 'event' and not h.document.tool_receipts_only
             and _term_matches(term, h.document.semantic_text) and has_recall_support(h)]
    if not receipts or not facts:
        return result
    ids = tuple(dict.fromkeys(mid for h in receipts for mid in h.document.source_message_ids))
    rows = {r.message_id for r in source.read_message_ids(ids)
            if r.role == 'event' and r.event_type == 'tool_event' and is_lookup_record(r.content)}
    lookups = {h.document.document_id for h in receipts if h.document.source_message_ids
               and rows.issuperset(h.document.source_message_ids)}
    if not lookups:
        return result
    lead = facts[0]
    if scorer and len(facts) > 1:
        prompt = f'{term}是谁，叫什么名字，名字是怎么来的？'
        # A name introduction may be one sentence in a long, multi-turn box.
        passages = [(h, sentence) for h in facts for sentence in
                    [s for s in re.split(r'[。；;！？\n]', h.document.semantic_text) if _term_matches(term, s)][:4]]
        try:
            scores = scorer(prompt, [sentence for _, sentence in passages])
            if passages and len(scores) == len(passages):
                lead = passages[max(range(len(passages)), key=scores.__getitem__)][0]
        except (OSError, ValueError, RuntimeError):
            pass  # The original fact ranking already has recall support.
    ordered = [lead, *(h for h in result.hits if h is not lead and h.document.document_id not in lookups),
               *(h for h in result.hits if h.document.document_id in lookups)]
    return replace(result, hits=tuple(ordered))


def independent_evidence(document, query, semantic, context, matched, rarity, *, known_keywords=None, topic_terms=None):
    """Choose the strongest independent, source-backed reason for a box."""
    if not query.private_dialogue:
        return '', 0.
    if document.document_id in query.source_match_box_ids and query.exact_source_match:
        return 'matching_original_exchange', max(.85, semantic or 0.)
    if query.located_box_id and query.located_box_id == document.document_id:
        return query.located_box_reason or 'shared_statement', semantic or 0.
    scoped_topic_terms = matched if topic_terms is None else topic_terms
    if any(rarity.get(term, 0.) >= .55 and
           any(_term_matches(term, topic) for topic in document.topics)
           for term in scoped_topic_terms) and (semantic or 0.) >= .40:
        return 'specific_topic_term', max(.55, semantic)
    def _is_known_kw(term: str) -> bool:
        return known_keywords is None or term in known_keywords or _normalized(term) in known_keywords

    q_norm = _normalized(query.text)
    if len(q_norm) >= 4 and (semantic or 0.) >= .40:
        rare_terms = [
            term for term in matched
            if len(_normalized(term)) >= 2
            and rarity.get(term, 0.) >= .62
            and _term_matches(term, document.semantic_text)
        ]
        distinct_rare = []
        for term in sorted(rare_terms, key=lambda t: (-len(_normalized(t)), t)):
            norm = _normalized(term)
            if any(norm == _normalized(kept) or norm in _normalized(kept) for kept in distinct_rare):
                continue
            distinct_rare.append(term)
        if (
            any(len(_normalized(term)) >= 3 and rarity.get(term, 0.) >= .62 for term in distinct_rare)
            or len(distinct_rare) >= 2
            or (
                (semantic or 0.) >= .42
                and any(
                    len(_normalized(term)) == 2 and _is_known_kw(term) and rarity.get(term, 0.) >= .68
                    for term in distinct_rare
                )
            )
        ):
            return 'rare_stored_keyword', max(.55, semantic)
    if (
        2 <= len(q_norm) <= 3
        and q_norm not in _STOP_TERMS
        and q_norm not in _SHORT_GREETING_STOP
        and (semantic or 0.) >= .45
        and rarity.get(q_norm, 0.) >= .58
        and _term_matches(q_norm, document.semantic_text)
        and (_is_known_kw(q_norm) or _is_short_content_phrase(q_norm))
    ):
        return 'rare_short_term', max(.55, semantic)
    if (len(document.event_ids) == 1 and query.reply_reference
            and query.date_from and query.date_from == query.date_to
            and (semantic or 0.) >= .43 and (context or 0.) >= .53):
        return 'dated_dialogue_reference', .5 * (semantic + context)
    if query.requested_hours and (semantic or 0.) >= .48 and len(document.event_nodes) == 1:
        from .source_time import instant
        from zoneinfo import ZoneInfo
        node = document.event_nodes[0]
        when = node.occurred_at or node.reported_at
        if when and instant(when).astimezone(ZoneInfo('Asia/Shanghai')).hour in query.requested_hours:
            return 'dated_time_of_day', semantic
    return '', 0.


def check_name_qualification(hits, query, scorer):
    """For a qualified name, independently compare what was said about it."""
    from dataclasses import replace
    import re
    groups = {}
    for i, hit in enumerate(hits):
        if hit.contextual_reason != 'specific_topic_term' or len(hit.matched_keywords) != 1:
            continue
        term = hit.matched_keywords[0]
        remainder = re.sub(re.escape(term), '', query.text, flags=re.I)
        if len(_normalized(remainder)) >= 10:
            groups.setdefault(remainder, []).append(i)
    for remainder, indices in groups.items():
        try:
            scores = scorer(remainder, [hits[i].document.semantic_text for i in indices])
        except (RuntimeError, ValueError, OSError):
            for i in indices:
                hits[i] = replace(hits[i], contextual_reason='')
            continue
        for i, value in zip(indices, scores, strict=True):
            if value < .50:
                hits[i] = replace(
                    hits[i],
                    contextual_reason='',
                    score=max(0.0, hits[i].score - 0.05),
                )
    return hits


def check_box_passages(hits, query, scorer):
    """A specific remembered detail can occupy only one clause of a longer box."""
    from dataclasses import replace
    import re
    from .recall_admission import has_recall_support

    cue = query.comparison_text or query.text
    shortlist = sorted((i for i, hit in enumerate(hits) if hit.document.source_layer == 'event'
                        and len(hit.document.event_ids) == 1 and (hit.semantic_score or 0.) >= .42),
                       key=lambda i: -hits[i].score)[:4]
    if not any(not hits[i].contextual_reason and not has_recall_support(hits[i]) for i in shortlist):
        return
    grams = _character_grams(cue)
    entries = []
    for i in shortlist:
        hit = hits[i]
        if hit.contextual_reason or (not query.date_from and hit.lexical_score < .20 and not _broad_overlap(query, hit)):
            continue
        summary = hit.document.semantic_text
        sentences = re.split(r'[。！？；;\n]', summary)
        parts = dict.fromkeys(s.strip() for sentence in sentences for s in (sentence, *sentence.split('，')))
        excerpts = [s for s in parts if 6 <= len(s) <= 180 and s != summary.strip('。')
                    and grams.intersection(_character_grams(s))]
        entries.extend((i, s) for s in excerpts[:12])
    if not entries:
        return
    try:
        scores = scorer(cue, [s for _, s in entries])
        best = {i: hits[i].semantic_score for i in shortlist}
        for (i, _), score in zip(entries, scores, strict=True):
            best[i] = max(best[i], score)
    except (ValueError, RuntimeError, OSError):
        return
    winner = max(best, key=best.get)
    score = best[winner]
    if (has_recall_support(hits[winner]) or hits[winner].contextual_reason or score < .55 or
            score <= max((value for i, value in best.items() if i != winner), default=0.) + .025):
        return
    hits[winner] = replace(hits[winner], score=max(score, hits[winner].score),
                           contextual_reason='matching_box_passage')


def _distinctive_clues(cue, summaries):
    """Score independent words by how rarely they appear in this day's boxes."""
    from collections import Counter
    from math import log
    from .continuation_content import content_terms
    from .recall import _STOP_TERMS

    # Either side can supply a complete word when speech and summary segment
    # differently. Latin terms still require their original word boundaries.
    cue = cue.casefold()
    terms = set(content_terms(cue, min_length=1))
    for summary in summaries.values():
        terms.update(t for t in content_terms(summary, min_length=1) if t in cue)
    terms = {t for t in terms - _STOP_TERMS if t in cue and _term_matches(t, cue)}
    matches = {i: [t for t in terms if t in summary and _term_matches(t, summary)]
               for i, summary in summaries.items()}
    frequency = Counter(t for row in matches.values() for t in row)
    evidence = []
    count = len(summaries)
    for i, words in matches.items():
        spans = []
        weight = 0.
        for term in sorted(words, key=lambda t: (-len(t), frequency[t], t)):
            if frequency[term] > max(1, count / 4):
                continue
            start = cue.index(term)
            end = start + len(term)
            if any(start < other_end and end > other_start for other_start, other_end in spans):
                continue
            spans.append((start, end))
            weight += min(3, len(term)) * log((count + 1) / (frequency[term] + .5))
        if len(spans) >= 2:
            evidence.append((weight, i))
    return sorted(evidence, reverse=True)


def check_dated_box(hits, cue, summary_scores):
    """Recover at most one missing box for an already date-scoped detail."""
    from dataclasses import replace
    from .recall_admission import has_recall_support

    boxes = [i for i, hit in enumerate(hits) if hit.document.source_layer == 'event'
             and len(hit.document.event_ids) == 1]
    admitted = sum(has_recall_support(hits[i]) for i in boxes)
    if len(boxes) < 2 or admitted >= 2:
        return
    similarity = {i: summary_scores[hits[i].document.document_id] for i in boxes}
    first, second = sorted(boxes, key=similarity.get, reverse=True)[:2]
    if similarity[first] < .40:
        return
    reason = 'dated_summary_lead'
    if not admitted and similarity[first] >= .48 and similarity[first] - similarity[second] >= .025:
        winner = first
    else:
        summaries = {i: hits[i].document.semantic_text.casefold() for i in boxes}
        evidence = _distinctive_clues(cue, summaries)
        if not evidence:
            return
        weight, winner = evidence[0]
        if (similarity[winner] < .40 or len(evidence) > 1 and weight <= evidence[1][0] * 1.10):
            return
        reason = 'distinctive_dated_details'
    hit = hits[winner]
    if not hit.contextual_reason and not has_recall_support(hit):
        hits[winner] = replace(hit, contextual_reason=reason, score=max(hit.score, similarity[winner]))


def rank_signals(document, query, semantic, context, lexical, *, direct_match, lexical_allowed, thematic=None):
    terms = tuple(dict.fromkeys(document.keywords))
    matched = tuple(term for term in terms if len(_normalized(term)) >= 2
                    and _term_matches(term, query.text))
    keyword = 1.0 if matched else 0.0
    tokens = _word_query_terms(query.text)
    topic = max((_word_coverage(query.text, [t for t in tokens if _term_matches(t, text)], [text])
                 for text in document.topics), default=0.)
    # Stored terms already participate in search_text and lexical coverage.
    # A single metadata hit must not replace that coverage with a full point.
    semantic_part = max(0., semantic or 0.)
    support = min(1., max(0., lexical))
    score = .75 * semantic_part + .25 * support
    if semantic is None:
        score = .75 * support
    # Topics corroborate an already relevant summary. Missing metadata does
    # not shrink its base score; broad themes cannot contribute ~.1 on their own.
    if semantic is not None and semantic >= .55:
        score += .02 * max(topic, max(0., thematic or 0.))
    if direct_match and lexical_allowed:
        score = max(score, .85)
    if not query.automatic:
        filters = sum(bool(value) for value in (query.subject_ids, query.event_types,
                      query.source_kinds, query.date_from or query.date_to))
        score = max(score, min(.56, .14 * filters))
    if context is not None and semantic is not None and semantic >= .42:
        score += .06 * max(0., context - semantic)
    if getattr(document, 'is_reread_echo', False) and not _REREAD_QUERY_RE.search(query.text):
        score *= .85
    return min(1., score), keyword, matched
