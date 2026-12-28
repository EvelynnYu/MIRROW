"""Evidence-based automatic admission, separate from ranking and tool search.

These are retrieval heuristics, not calibrated probabilities or event identity.
Recent dialogue nominates and ranks; admission requires the current query.
"""
from __future__ import annotations

import re
from dataclasses import replace
from statistics import median
from typing import Sequence
from .recall import _term_matches

_WEAK_FALLBACK_MAX_HITS = 2

_GENERIC_ASK_NOUNS = frozenset({
    "价格", "价钱", "费用", "花销", "花费", "金额", "钱数", "开支", "开销", "支出", "价位",
    "时候", "时间", "日期", "几点", "哪天", "地点", "位置", "地方", "地址",
    "东西", "事情", "物件", "问题", "原因", "结果", "经过", "名字", "情况",
    "后来", "以前", "之前", "当时", "最后", "现在", "大概", "大约", "一下", "那个", "这个",
})
_GENERIC_SINGLE_CHAR_RE = re.compile(r"^[的了吗呢呀啊吧着过是在有去买花看说拿]$")
_PRICE_ASK_RE = re.compile(r"多少钱|多少|花了|花销|花费|价格|价钱|费用|开销|开支|几块|几毛|几元|售价|单价|报价")
_PRICE_DOC_RE = re.compile(r"(?:\d+(?:\.\d+)?\s*(?:元|块|毛|角|分|美元|刀|日元|欧元|¥|￥)|¥\s*\d|￥\s*\d|报价|花了|付了|售价|单价|免费)")
_TIME_ASK_RE = re.compile(r"几点|什么时候|几号|哪天|多晚|多久")
_TIME_DOC_RE = re.compile(r"\d{1,2}[:：]\d{2}|[早中晚夜深]上|凌晨|傍晚|半夜|周末|周[一二三四五六日天]|月\d{1,2}[日号]?")
_PLACE_ASK_RE = re.compile(r"在哪[里儿]?|哪[里儿]|位置|地址|放哪|藏哪|哪家")
_PLACE_DOC_RE = re.compile(r"[在去到住放藏搁].{1,8}[里上下旁外边门窗柜桌包箱店站园馆屋室]|玄关|客厅|卧室|阳台|楼下|抽屉|冰箱|机场|车站|书桌|公园")
_HISTORY_OR_INQUIRY_RE = re.compile(
    r"以前|之前|早先|从前|最初|一开始|原来|原先|当初|上次|那次|那回|那天|昨天|昨晚|前天|上周|上个月|去年|"
    r"还记得|想起来|来着|后来|最后|到底|究竟|曾经|当年|旧|老早|还是和|和以前|和上次|像以前|跟之前|这个日子"
)
_BARE_SOCIAL_ACK_RE = re.compile(
    r"^(?:嗯+|哦+|啊+|好[呀啊吧的]?|行[吧呀]?|对[呀啊的]?|是[的呀啊]?|收到|知道[了啦]?|"
    r"晚安|早安|午安|拜拜|再见|先这样|回头聊|明天见|谢谢你?|哈哈+|完了)[。！？!~～\s]*$"
)
_BARE_PRONOUN_QUERY_RE = re.compile(
    r"^(?:那个|这个|它|他|她)(?:后来|之后|最后|现在)?(?:怎么样|怎样|怎么了|如何|呢|了)?[？?。!！\s]*$"
)
_PLAN_QUOTE_PHASE_RE = re.compile(r"报价|打算|计划|准备|喊|想买|原本|最初|尚未|没下单|取消|未买")
_ACTUAL_OUTCOME_PHASE_RE = re.compile(r"实际|真正|最后|终于|到手|买了|买下|花了|付了|成交|后来")


def _topic_has_current_anchor(hit):
    """Weak semantic agreement also needs a topic term in the current match.

    A lone English function word is not enough to identify a topic. Named
    entities already have the stored-term/exact-match paths below.
    """
    terms = {term for term in hit.matched_terms
             if any(_term_matches(term, topic) for topic in hit.document.topics)}
    return any(re.search(r'[^a-z0-9_.-]', term, re.I) for term in terms) or len(terms) >= 2


def _has_meaningful_matched_term(hit) -> bool:
    terms = tuple(getattr(hit, 'matched_terms', ()) or ())
    return any(re.search(r'[^a-z0-9_.-]', term, re.I) for term in terms) or len(terms) >= 2


def recall_support_reason(hit):
    contextual = getattr(hit, 'contextual_reason', '')
    if contextual == 'name_without_topic_support':
        return 'none', 'name_without_topic_support'
    if contextual == 'weak_evidence_fallback':
        return 'weak_fallback', 'weak_evidence_fallback'
    if contextual:
        return 'strong', contextual
    lexical_allowed = getattr(hit, 'lexical_support_allowed', True)
    # One shared title is not enough for a longer question about a particular
    # experience. The rest of the query must also overlap the source material.
    if (lexical_allowed and getattr(hit, 'keyword_score', 0.) >= 1.
            and hit.lexical_score >= .20):
        return 'strong', 'current_stored_term'
    if lexical_allowed and hit.direct_match:
        return 'strong', 'current_lexical'
    semantic = hit.semantic_score
    if semantic is not None and semantic >= .55:
        return 'strong', 'current_semantic'
    thematic = getattr(hit, 'topic_score', None)
    if (semantic is not None and semantic >= .50 and thematic is not None and thematic >= .42
            and _topic_has_current_anchor(hit)):
        return 'strong', 'summary_and_topic_semantic'
    if semantic is not None and getattr(getattr(hit, 'document', None), 'source_layer', '') == 'event':
        if (
            (semantic >= .535 and hit.lexical_score >= .05)
            or (semantic >= .52 and hit.lexical_score >= .08 and _has_meaningful_matched_term(hit))
        ):
            return 'secondary', 'semantic_secondary'
    # Optional embeddings can be unavailable; keep genuine lexical recovery.
    if lexical_allowed and semantic is None and hit.lexical_score >= .45:
        return 'strong', 'lexical_without_embeddings'
    return 'none', 'insufficient_query_support'


def _distinctive_target_nouns(query_text: str) -> tuple[str, ...]:
    import jieba.posseg as pseg

    clean = str(query_text or "").strip()
    if not clean:
        return ()
    nouns: list[str] = []
    seen: set[str] = set()
    for word, tag in pseg.cut(clean):
        cf = word.strip().casefold()
        if len(cf) < 2 or cf in _GENERIC_ASK_NOUNS or _GENERIC_SINGLE_CHAR_RE.fullmatch(cf):
            continue
        if tag.startswith("n") or tag == "eng":
            if cf not in seen:
                seen.add(cf)
                nouns.append(cf)
    return tuple(nouns)


def _has_unrecorded_entity_conflict(target_nouns: Sequence[str], doc_text: str) -> bool:
    if not target_nouns:
        return False
    hay = str(doc_text or "").casefold()
    if not hay:
        return True
    for noun in target_nouns:
        if noun in hay:
            return False
        if not re.search(r"[a-z0-9]", noun) and len(noun) >= 3:
            if any(noun[i : i + 2] in hay for i in range(len(noun) - 1)):
                return False
    return True


def _attribute_domain_corroborated(query_text: str, doc_text: str) -> bool:
    if _PRICE_ASK_RE.search(query_text) and _PRICE_DOC_RE.search(doc_text):
        return True
    if _TIME_ASK_RE.search(query_text) and _TIME_DOC_RE.search(doc_text):
        return True
    if _PLACE_ASK_RE.search(query_text) and _PLACE_DOC_RE.search(doc_text):
        return True
    return False


def _query_has_weak_fallback_intent(query) -> bool:
    from .material_routing import asks_about_detail

    text = str(getattr(query, "text", "") or "").strip()
    if not text or _BARE_SOCIAL_ACK_RE.fullmatch(text):
        return False
    if len(re.sub(r"[\s\W_]+", "", text)) < 3:
        return False
    if getattr(query, "date_from", "") or getattr(query, "compare_box_passages", False):
        return True
    return bool(asks_about_detail(text) or _HISTORY_OR_INQUIRY_RE.search(text))


def _date_overlaps_window(doc, date_from: str, date_to: str) -> bool:
    if not date_from:
        return False
    end_bound = date_to or date_from
    for start, end in (
        (doc.date_from, doc.date_to),
        (doc.active_date_from, doc.active_date_to),
    ):
        if start or end:
            if (not end or end >= date_from) and (not start or start <= end_bound):
                return True
    return False


def _bigram_jaccard(text_a: str, text_b: str) -> float:
    a_clean = re.sub(r"[\s\W_]+", "", str(text_a or "").casefold())
    b_clean = re.sub(r"[\s\W_]+", "", str(text_b or "").casefold())
    if len(a_clean) < 2 or len(b_clean) < 2:
        return 0.0
    grams_a = {a_clean[i : i + 2] for i in range(len(a_clean) - 1)}
    grams_b = {b_clean[i : i + 2] for i in range(len(b_clean) - 1)}
    if not grams_a or not grams_b:
        return 0.0
    return len(grams_a & grams_b) / len(grams_a | grams_b)


def _doc_content_text(doc) -> str:
    body = " ".join(
        str(part)
        for part in (
            getattr(doc, "summaries", ())
            or ((getattr(doc, "display_text", ""),) if getattr(doc, "display_text", "") else ())
        )
        if part
    ).strip()
    return body or str(getattr(doc, "search_text", "") or "").strip()


def _is_redundant_with_selected(
    doc,
    cand_content: str,
    seen_events: set[str],
    chosen_texts_by_mid: dict[str, list[str]],
) -> bool:
    if doc.event_ids:
        return set(doc.event_ids).issubset(seen_events)
    if not doc.source_message_ids or not chosen_texts_by_mid:
        return False
    for mid in doc.source_message_ids:
        for prev_text in chosen_texts_by_mid.get(mid, ()):
            if _bigram_jaccard(cand_content, prev_text) >= 0.75:
                return True
    return False


def _adds_distinct_coverage(
    hit,
    existing_hits: Sequence,
    query_terms: Sequence[str],
    target_nouns: Sequence[str],
    sem_val: float,
    existing_subject_nouns: Sequence[str] = (),
    top_existing_sem: float | None = None,
) -> bool:
    if not existing_hits:
        return True
    doc = hit.document
    cand_text = _doc_content_text(doc).casefold()
    cand_date = doc.date_from or doc.active_date_from

    existing_dates = {
        (h.document.date_from or h.document.active_date_from)
        for h in existing_hits
        if (h.document.date_from or h.document.active_date_from)
    }
    existing_texts = [_doc_content_text(h.document).casefold() for h in existing_hits]
    shares_target_subject = bool(target_nouns) and not _has_unrecorded_entity_conflict(target_nouns, cand_text)
    shares_existing_subject = bool(existing_subject_nouns) and any(noun in cand_text for noun in existing_subject_nouns)
    subject_aligned = shares_target_subject or shares_existing_subject

    for term in query_terms:
        tf = term.casefold()
        if (
            tf in cand_text
            and not any(tf in ext for ext in existing_texts)
            and (not target_nouns or subject_aligned or tf in target_nouns)
        ):
            return True

    cand_is_quote = bool(_PLAN_QUOTE_PHASE_RE.search(cand_text)) and not bool(_ACTUAL_OUTCOME_PHASE_RE.search(cand_text))
    cand_is_actual = bool(_ACTUAL_OUTCOME_PHASE_RE.search(cand_text))
    ext_joined = "\n".join(existing_texts)
    ext_is_quote = bool(_PLAN_QUOTE_PHASE_RE.search(ext_joined)) and not bool(_ACTUAL_OUTCOME_PHASE_RE.search(ext_joined))
    ext_is_actual = bool(_ACTUAL_OUTCOME_PHASE_RE.search(ext_joined))
    if ((cand_is_quote and ext_is_actual) or (cand_is_actual and ext_is_quote)) and (subject_aligned or not target_nouns):
        return True

    max_sim = max((_bigram_jaccard(cand_text, ext) for ext in existing_texts), default=0.0)
    if cand_date and existing_dates and cand_date not in existing_dates:
        if subject_aligned and max_sim < 0.65:
            return True
    close_salience_complement = top_existing_sem is not None and sem_val >= (top_existing_sem - 0.15)
    return (not target_nouns or subject_aligned or close_salience_complement) and sem_val >= 0.49 and max_sim < 0.45


def select_weak_fallback_hits(
    query,
    summary_hits,
    rejected_insufficient_hits,
    *,
    existing_selected: Sequence = (),
    max_hits: int = _WEAK_FALLBACK_MAX_HITS,
):
    """Select up to 2 bounded supplementary candidates aligned with the unified contract.

    - Missing 2-char target-noun overlap acts as a ranking signal, not a hard veto.
    - No single global semantic floor acts as an uncrossable boundary.
    - When strong/secondary hits already exist, adds only candidates providing distinct
      missing evidence without displacing existing hits.
    """
    from .continuation_content import content_terms

    cap = min(int(max_hits), _WEAK_FALLBACK_MAX_HITS)
    if cap <= 0 or not getattr(query, "automatic", False) or not rejected_insufficient_hits:
        return []
    if not _query_has_weak_fallback_intent(query):
        return []

    is_multi_day = bool(
        getattr(query, "date_from", "")
        and getattr(query, "date_to", "")
        and query.date_from < query.date_to
    )
    allowed_layers = {"event", "period"} if is_multi_day else {"event"}
    selected_ids = {(h.document.source_layer, h.document.document_id) for h in existing_selected}
    rejected_sem_scores = [
        float(h.semantic_score)
        for h in rejected_insufficient_hits
        if getattr(h, "semantic_score", None) is not None
    ]
    non_selected_sem_scores = [
        float(h.semantic_score)
        for h in summary_hits
        if getattr(h, "semantic_score", None) is not None
        and (h.document.source_layer, h.document.document_id) not in selected_ids
    ]
    baseline_scores = non_selected_sem_scores if len(non_selected_sem_scores) >= 2 else (
        rejected_sem_scores if len(rejected_sem_scores) >= 2 else [
            float(h.semantic_score)
            for h in summary_hits
            if getattr(h, "semantic_score", None) is not None
        ]
    )
    pool_median = float(median(baseline_scores)) if baseline_scores else 0.0

    query_text = str(getattr(query, "text", "") or "")
    target_nouns = _distinctive_target_nouns(query_text)
    existing_subject_nouns: list[str] = []
    if existing_selected:
        seen_ext_nouns: set[str] = set()
        for ext_hit in existing_selected:
            for noun in _distinctive_target_nouns(_doc_content_text(ext_hit.document)):
                if noun in {"实际", "最初", "原本", "原先", "计划", "打算", "准备", "报价", "下单"}:
                    continue
                if noun not in seen_ext_nouns:
                    seen_ext_nouns.add(noun)
                    existing_subject_nouns.append(noun)
    q_terms = sorted(
        (t for t in content_terms(query_text) if t not in _GENERIC_ASK_NOUNS),
        key=lambda t: (-len(t), t),
    )
    is_bare_pronoun = bool(_BARE_PRONOUN_QUERY_RE.fullmatch(query_text.strip()))

    seen_docs: set[tuple[str, str]] = set(selected_ids)
    seen_events: set[str] = {eid for h in existing_selected for eid in h.document.event_ids}
    chosen_texts_by_mid: dict[str, list[str]] = {}
    for h in existing_selected:
        h_content = _doc_content_text(h.document)
        for mid in h.document.source_message_ids:
            chosen_texts_by_mid.setdefault(mid, []).append(h_content)
    top_existing_sem = max(
        (float(h.semantic_score) for h in existing_selected if getattr(h, "semantic_score", None) is not None),
        default=None,
    )

    ranked: list[tuple[float, bool, bool, object]] = []
    for hit in rejected_insufficient_hits:
        doc = getattr(hit, "document", None)
        if doc is None or doc.source_layer not in allowed_layers:
            continue
        identity = (doc.source_layer, doc.document_id)
        if identity in seen_docs:
            continue
        doc_content = _doc_content_text(doc)
        if _is_redundant_with_selected(doc, doc_content, seen_events, chosen_texts_by_mid):
            continue

        sem = getattr(hit, "semantic_score", None)
        if sem is None:
            continue
        sem_val = float(sem)
        lex_val = float(getattr(hit, "lexical_score", 0.0))
        noun_match = bool(target_nouns) and not _has_unrecorded_entity_conflict(target_nouns, doc_content)

        margin = max(0.0, sem_val - pool_median) if len(baseline_scores) >= 2 else 0.0
        lexical_ok = (
            getattr(hit, "lexical_support_allowed", True)
            and lex_val >= 0.06
            and _has_meaningful_matched_term(hit)
            and sem_val >= 0.38
        )
        date_ok = (
            _date_overlaps_window(doc, getattr(query, "date_from", ""), getattr(query, "date_to", ""))
            and sem_val >= 0.38
        )
        single_cand_corroborated = (
            bool(existing_selected)
            or noun_match
            or _attribute_domain_corroborated(query_text, doc_content)
        )
        semantic_salience_ok = not is_bare_pronoun and (
            (len(baseline_scores) >= 2 and sem_val >= 0.45 and margin >= 0.08)
            or (len(baseline_scores) == 1 and sem_val >= 0.48 and single_cand_corroborated)
        )
        if not (lexical_ok or date_ok or semantic_salience_ok):
            continue
        if existing_selected and not _adds_distinct_coverage(
            hit, existing_selected, q_terms, target_nouns, sem_val, existing_subject_nouns, top_existing_sem
        ):
            continue

        noun_adj = (0.06 if noun_match else -0.05) if target_nouns else 0.0
        attr_bonus = 0.04 if _attribute_domain_corroborated(query_text, doc.search_text) else 0.0
        composite = (
            sem_val
            + 0.15 * min(margin, 0.25)
            + (0.18 * min(lex_val, 0.40) if lexical_ok else 0.0)
            + (0.08 if date_ok else 0.0)
            + noun_adj
            + attr_bonus
        )
        ranked.append((composite, bool(lexical_ok or date_ok), noun_match, hit))

    if not ranked:
        return []
    ranked.sort(key=lambda item: item[0], reverse=True)

    selected = []
    chosen_pool = list(existing_selected)
    pool_top_sem = top_existing_sem
    for _composite, has_corrob, _noun_match, hit in ranked:
        doc = hit.document
        identity = (doc.source_layer, doc.document_id)
        if identity in seen_docs:
            continue
        doc_content = _doc_content_text(doc)
        if _is_redundant_with_selected(doc, doc_content, seen_events, chosen_texts_by_mid):
            continue
        cand_sem = float(hit.semantic_score or 0.0)
        if chosen_pool and not _adds_distinct_coverage(
            hit, chosen_pool, q_terms, target_nouns, cand_sem, existing_subject_nouns, pool_top_sem
        ):
            continue
        # Keep uncorroborated empty-selection clues bounded to at most 1 item.
        if not existing_selected and selected and not has_corrob:
            continue
        seen_docs.add(identity)
        seen_events.update(doc.event_ids)
        for mid in doc.source_message_ids:
            chosen_texts_by_mid.setdefault(mid, []).append(doc_content)
        tagged = replace(hit, contextual_reason="weak_evidence_fallback")
        selected.append(tagged)
        chosen_pool.append(tagged)
        if getattr(hit, "semantic_score", None) is not None:
            pool_top_sem = cand_sem if pool_top_sem is None else max(pool_top_sem, cand_sem)
        if len(selected) >= cap:
            break
    return selected


def recall_support_level(hit):
    return recall_support_reason(hit)[0]


def has_recall_support(hit):
    return recall_support_level(hit) != 'none'


