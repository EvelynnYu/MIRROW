"""Ranking signals; stored meaningful terms supplement full-summary semantics."""
from .recall import _normalized, _character_grams, _term_matches


def independent_evidence(document, query, semantic, context, matched, rarity):
    """Choose the strongest independent, source-backed reason for a box."""
    if not query.private_dialogue:
        return '', 0.
    if query.located_box_id and query.located_box_id == document.document_id:
        return query.located_box_reason or 'shared_statement', semantic or 0.
    if any(rarity.get(term, 0.) >= .55 and
           any(_term_matches(term, topic) for topic in document.topics)
           for term in matched) and (semantic or 0.) >= .40:
        return 'specific_topic_term', max(.55, semantic)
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
                hits[i] = replace(hits[i], contextual_reason='name_without_topic_support')
        if len(groups) == 1 and all(hits[i].contextual_reason == 'name_without_topic_support' for i in indices):
            name = hits[indices[0]].matched_keywords[0]
            for i, hit in enumerate(hits):
                if not hit.direct_match and not hit.matched_keywords and not _term_matches(name, hit.document.search_text):
                    hits[i] = replace(hit, contextual_reason='name_without_topic_support')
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
        if hit.contextual_reason or (not query.date_from and hit.lexical_score < .20):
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


def rank_signals(document, query, semantic, context, lexical, *, direct_match, lexical_allowed, thematic=None):
    terms = tuple(dict.fromkeys(document.keywords))
    matched = tuple(term for term in terms if len(_normalized(term)) >= 2
                    and _term_matches(term, query.text))
    keyword = 1.0 if matched else 0.0
    query_grams = _character_grams(query.text)
    topic = max((len(query_grams & _character_grams(text)) / max(1, len(query_grams))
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
    return min(1., score), keyword, matched
