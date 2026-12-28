"""Read-only recent dialogue support, separate from the authoritative query.

The automatic path uses full context to nominate candidates and user context
to rank them; neither independently grants admission. Legacy explicit-reference
variants remain available to callers that intentionally request query expansion.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Sequence

from behavior_scheduler.bookshelf_search import sanitize_archive_text

from .conversation_source import ConversationMessage


DIALOGUE_NAMES = {"user": "人类伙伴", "assistant": "AI"}


_REFERENCE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("plural", re.compile(r"那(?:两|2)(?:个|件|次|条|种|位)?|那俩|这俩|它们|他们|她们")),
    ("event", re.compile(r"这件事|那件事|这回事|那回事|这一次|那一次|这次|那次|那回")),
    ("object", re.compile(r"这个(?!月|星期|礼拜|季度)|那个|这些|那些|前面(?:说|提)的|刚才(?:说|提)的|之前那个")),
)
_CORRECTION_CUE_RE = re.compile(
    r"不对|不是(?:这|那)|记错|记岔|搞错|搞混|说错|好像是|应该是|可能是|其实是|换成|更早|往前|再早|早一点|晚一点|前一天|后一天"
)
_APPROX_CUE_RE = re.compile(r"大概|大约|好像|兴许|可能是|应该是|前后|左右")
_CORRECTION_STRIP_RE = re.compile(
    r"不对|不是(?:这|那)|记错|记岔|搞错|搞混|说错|好像是|应该是|可能是|其实是|"
    r"换成|更早|往前|再早|早一点|晚一点|前一天|后一天|那个|这个|这件|那件|那次|这次|一次|"
    r"好像|应该|可能|其实|[我的了是吧嘛呢啊呀哦嗯哈诶唉啦么件事回\s\W_]+"
)


_ENTITY_CORRECTION_RE = re.compile(
    r"(?<![是不如果若要])不是\s*(?P<old>[^，,。！？!?\s]{1,12})\s*(?:的)?[，,\s]*(?:而是|是|换成|我说的是|说的是|指)\s*(?P<new>[^，,。！？!?]{1,24})"
)
_ENTITY_CORRECTION_REV_RE = re.compile(
    r"(?:^|[，,])\s*(?:而是|是|我说的是|指)?\s*(?P<new>[^，,。！？!?]{1,16})\s*[，,]\s*(?<![是不如果若要])不是\s*(?P<old>[^，,。！？!?\s]{1,12})"
)
_FOLLOWUP_ASK_RE = re.compile(
    r"[？?]|什么时候|什么|啥|多少钱|多少|几[个块元点次回位天年岁]?|哪[里儿个边位款天]|怎样|怎么|为何|为什么|后来|是不是|有没有|"
    r"买了|卖了|去了|花了|说过|提到|在哪|放哪|藏哪|价格|价钱|费用|叫啥|名字|来着|到手|发现|呢$"
)
_DISTINGUISHING_MODIFIER_RE = re.compile(
    r"^(?:(?:左边|右边|上面|下面|前面|后面|中间|第[一二三四五六七八九十\d]+[个只台件款家位]?|"
    r"刚才(?:你|我)?说的?|之前(?:你|我)?说的?)[的]?(?:那[个只台件款家位]|这[个只台件款家位])?|"
    r"(?:左边|右边)那[个只台件款家位]|第[一二三四五六七八九十\d]+[个只台件款家位])$|"
    r"(?:左边|右边|上面|下面|报价|刚才|第[一二三四五六七八九十\d]+)[^，,。！？!?\s]{0,6}(?:那|这)[个只台件款家位]"
)
_DEMONSTRATIVE_CLASSIFIER_RE = re.compile(
    r"(?:那|这)(?:两|2)?(?:个|只|台|件|款|家|位|家店|条|张|双|把)|刚才(?:你|我)?说的?|前面(?:说|提)的|之前那个"
)
_GENERIC_K_PROMPT_RE = re.compile(
    r"^(?:你是说|你是指|你是问|你问的是|你说的是)|"
    r"^(?:怎么了|没事吧|睡得好吗|你昨晚睡得好吗|吃了吗|吃饭了吗|醒了吗|忙吗|累不累|还好吗|早安|晚安|午安|真的吗|是吗|然后呢)[？?。!！]*$"
)
_BARE_CLOSING_OR_ACK_RE = re.compile(
    r"^(?:嗯+|哦+|啊+|好[呀啊吧的]?|行[吧呀]?|对[呀啊的]?|是[的呀啊]?|收到|知道[了啦]?|晚安|早安|午安|拜拜|再见|先这样|回头聊|明天见|谢谢|哈哈+)[。！？!~～\s]*$"
)
_TOPIC_RESET_RE = re.compile(r"先不说|不说这|不说那|换个话题|岔开|另外说")
_EXPLICIT_DATE_IN_Q_RE = re.compile(r"\d{4}年|\d{1,2}月\d{1,2}[日号]?|\d{1,2}[日号]")
_IMPLICIT_BACKREF_RE = re.compile(r"当时|那时|那会儿|后来|最后|原本|原来|结果|上面|下面|里面|外面|旁边|窗外|门外|门口")
_ACK_LEAD_RE = re.compile(r"^(?:嗯+|哦+|对|好|是|那|然后|所以)(?:[，,\s]+|(?=(?:花|买|卖|去|叫|写|拿|放|藏|找|算|定|选|发|说|看|吃|喝|最后|后来|价格|价钱|多少钱|什么|啥|几|哪|怎么)))")
_IMPLICIT_SLOT_STRIP_RE = re.compile(
    r"最后|当时|那时|那会儿|原本|原来|到底|究竟|窗外|门外|门口|外面|里面|上面|下面|旁边|"
    r"价格|价钱|费用|多少钱|多少|几[个块元点次回位天年岁]?|颜色|位置|地址|名字|什么时候|什么|啥|怎么|哪里|哪儿|哪天|是谁|"
    r"到手了?吗?|买了|卖了|去了|花了|发现|说过|提到|来着|然后|家里?|她家|他家|左边|右边|上面|下面|"
    r"第[一二三四五六七八九十\d]+[个只台件款家位]?|呀|啊|呢|吧|吗|的|了|有|去|都|叫"
)
_REFERENT_STRIP_RE = re.compile(
    r"嗯+|哦+|啊+|呀+|对+呀?|好+的?|那(?:两|2)?(?:个|件|台|次|条|种|位|家|只)|"
    r"这(?:两|2)?(?:个|件|台|次|条|种|位|家|只)|它们|他们|她们|这回事|那回事|这件事|那件事|"
    r"前面(?:说|提)的|刚才(?:你|我)?说的?|之前那个|多少钱|多少|几[个块元点次回位天年岁]?|什么时候|什么|啥|哪里|哪儿|在哪|哪天|"
    r"价格|价钱|费用|怎么|为什么|后来|是不是|有没有|买了|花了|到手|发现|来着|叫|吗|呢|吧|啊|的|是|了|都|去|[，,。！？!?\s]+"
)
_TRAILING_PRONOUN_RE = re.compile(
    r"[，,、\s]*(?:那个|这个|那台|这台|那件|这件|那家|这家|那只|这只|那位|这位|那款|这款|的)?$"
)
_CORR_ENTITY_ASK_SPLIT_RE = re.compile(
    r"^(?P<ent>.+?)(?P<ask>(?:最后|究竟|到底|有没有|是不是|买了|到手|花了|多少钱).*)$"
)
_NEGATED_CLAUSE_RE = re.compile(
    r"(?:^|[，,；;])\s*(?:没|没有|不是|别|并未)(?:买|选|要|去|用|吃|喝|拿|订|下单)?[^，,。！？!?]*"
)


def _strip_old_entity(text: str, old: str) -> str:
    cleaned = str(text or "")
    for token in (
        f"{old}那个",
        f"{old}这个",
        f"{old}那台",
        f"{old}这台",
        f"{old}那件",
        f"{old}这件",
        old,
    ):
        cleaned = cleaned.replace(token, " ")
    cleaned = re.sub(r"[，,、\s]+", " ", cleaned).strip(" ，,。！？!?")
    return _TRAILING_PRONOUN_RE.sub("", cleaned).strip(" ，,。！？!?")


def _clean_new_entity(raw_new: str) -> str:
    cleaned = re.sub(
        r"(?:那个|这个|那台|这台|那件|这件|那只|这只|那款|这款|的)?[啊呀吧呢吗啦。！？!?\s]*$",
        "",
        str(raw_new or "").strip(),
    )
    return cleaned.strip(" ，,。！？!?")


def _substantive_chars_len(text: str) -> int:
    return len(re.sub(r"[\s\W_]+", "", str(text or "")))


def _extract_topic_reset_query(original: str) -> str:
    if not _TOPIC_RESET_RE.search(original):
        return ""
    clauses = [c.strip() for c in re.split(r"[，,；;。！？!?\n]+", original) if c.strip()]
    for idx, clause in enumerate(clauses):
        if _TOPIC_RESET_RE.search(clause):
            tail = "，".join(clauses[idx + 1 :]).strip()
            if _substantive_chars_len(tail) >= 4:
                return tail + ("？" if original.rstrip().endswith(("？", "?")) and not tail.endswith(("？", "?")) else "")
            return ""
    return ""


_CLOSING_BOUNDARY_RE = re.compile(
    r"^(?:嗯+|好[呀啊吧的]?|行[吧呀]?|早安|晚安|午安|拜拜|再见|先这样|回头聊|明天见|睡[了啦])[。！？!~～\s]*$"
)


def _trim_at_closing_boundary(messages: Sequence[ConversationMessage]) -> list[ConversationMessage]:
    last_close = -1
    for idx, msg in enumerate(messages):
        content = str(getattr(msg, "content", "") or "").strip()
        if _CLOSING_BOUNDARY_RE.fullmatch(content) and re.search(r"晚安|早安|午安|拜拜|再见|先这样|回头聊|明天见|睡[了啦]", content):
            last_close = idx
    return list(messages[last_close + 1 :]) if last_close >= 0 else list(messages)


def _affirmative_anchor(text: str) -> str:
    clean = str(text or "").strip(" ，,。！？!?")
    if not clean:
        return ""
    stripped = _NEGATED_CLAUSE_RE.sub("", clean).strip(" ，,。！？!?")
    return stripped if _substantive_chars_len(stripped) >= 3 else clean


def _choose_candidate_by_modifier(modifier_chars: str, candidates: Sequence[str]) -> str:
    if modifier_chars and len(modifier_chars) >= 2:
        for cand in reversed(list(candidates)):
            if modifier_chars in cand:
                return cand
    return candidates[-1] if candidates else ""


def _is_novel_self_contained_entity(remainder: str, recent_texts: Sequence[str]) -> bool:
    """Return True when remainder introduces a standalone noun absent from recent turns."""
    clean = str(remainder or "").strip()
    if len(clean) < 2:
        return False
    import jieba.posseg as pseg

    recent_joined = "\n".join(recent_texts).casefold()
    generic_slots = {
        "价格", "价钱", "费用", "名字", "颜色", "时间", "日期", "东西", "地方",
        "事情", "报价", "最后", "原来", "以前", "之前", "后来", "现在", "昨晚",
    }
    concrete_nouns = [
        word
        for word, tag in pseg.cut(clean)
        if len(word) >= 2 and (tag.startswith("n") or tag == "eng") and word.casefold() not in generic_slots
    ]
    if not concrete_nouns:
        return False
    if recent_joined and all(noun.casefold() not in recent_joined for noun in concrete_nouns):
        return True
    if len(clean) >= 4 and len(concrete_nouns) >= 1 and any(noun.casefold() in clean.casefold() for noun in concrete_nouns):
        # e.g. "周末温度计" when recent turn switched to "湿度计" or asked a standalone topic
        return len(clean) >= 4
    return False


def raw_followup_modifier_chars(original: str) -> str:
    """Extract non-slot distinguishing modifier characters from a follow-up utterance."""
    bare = _IMPLICIT_SLOT_STRIP_RE.sub("", _REFERENT_STRIP_RE.sub("", str(original or "")))
    clean = re.sub(r"[\s\W_]+", "", bare)
    return clean if len(clean) >= 2 else ""


def _resolve_referent_followup(
    original: str,
    kind: str,
    user_contents: Sequence[str],
    assistant_contents: Sequence[str],
    reply_to_question: bool,
) -> tuple[str, str, str, str, str, str]:
    """Resolve explicit or implicit referential follow-ups without overwriting user anchors.

    Returns ``(inherited_referent, referent_source, resolved_query, anchored_query, corrected_old_entity, corrected_new_entity)``.
    """
    last_reply = assistant_contents[-1] if assistant_contents else ""
    corr = _ENTITY_CORRECTION_RE.search(original) or _ENTITY_CORRECTION_REV_RE.search(original)
    if corr:
        old = corr.group("old").strip(" ，,。！？!?的")
        raw_new = corr.group("new")
        split_ask = _CORR_ENTITY_ASK_SPLIT_RE.match(raw_new.strip())
        extra_ask = ""
        if split_ask:
            new_clean = _clean_new_entity(split_ask.group("ent"))
            extra_ask = split_ask.group("ask").strip(" ，,")
        else:
            new_clean = _clean_new_entity(raw_new)
        trailing = original[corr.end() :].lstrip(" ，,、；;").strip()
        if extra_ask:
            trailing = f"{extra_ask} {trailing}".strip() if trailing else extra_ask
        has_context_match = any(old and old in item for item in (*user_contents[-2:], *assistant_contents[-2:]))
        has_ref_or_ask = bool(
            has_context_match
            or kind
            or _DEMONSTRATIVE_CLASSIFIER_RE.search(original)
            or _FOLLOWUP_ASK_RE.search(original)
        )
        if old and new_clean and old != new_clean and has_ref_or_ask:
            for prev in reversed(list(user_contents[-2:])):
                if old not in prev:
                    continue
                stripped = _strip_old_entity(prev, old)
                if _substantive_chars_len(stripped) >= 3:
                    suffix = f" {trailing}" if trailing and trailing not in stripped else ""
                    new_part = "" if new_clean in stripped else f" {new_clean}"
                    combined = f"{stripped}{new_part}{suffix}".strip()[:220]
                    aff_prev = _affirmative_anchor(prev)
                    aff_stripped = _strip_old_entity(aff_prev, old) if old in aff_prev else aff_prev
                    aff_new = "" if new_clean in aff_stripped else f" {new_clean}"
                    anchored = f"{aff_stripped}{aff_new}{suffix}".strip()[:160]
                    return combined, "user", combined, anchored, old, new_clean
            for prev_k in reversed(list(assistant_contents[-2:])):
                if old not in prev_k:
                    continue
                stripped = _strip_old_entity(prev_k, old)
                if _substantive_chars_len(stripped) >= 3:
                    suffix = f" {trailing}" if trailing and trailing not in stripped else ""
                    new_part = "" if new_clean in stripped else f" {new_clean}"
                    combined = f"{stripped}{new_part}{suffix}".strip()[:220]
                    aff_prev = _affirmative_anchor(prev_k)
                    aff_stripped = _strip_old_entity(aff_prev, old) if old in aff_prev else aff_prev
                    aff_new = "" if new_clean in aff_stripped else f" {new_clean}"
                    anchored = f"{aff_stripped}{aff_new}{suffix}".strip()[:160]
                    return combined, "assistant", combined, anchored, old, new_clean
            combined = f"{new_clean} {trailing}".strip()[:220]
            return combined, "user", combined, combined, old, new_clean

    if _BARE_CLOSING_OR_ACK_RE.fullmatch(original.strip()):
        return "", "", "", "", "", ""
    if _TOPIC_RESET_RE.search(original):
        return "", "", "", "", "", ""

    has_modifier = bool(_DISTINGUISHING_MODIFIER_RE.search(original) or _DEMONSTRATIVE_CLASSIFIER_RE.search(original))
    if not _FOLLOWUP_ASK_RE.search(original) and not has_modifier:
        return "", "", "", "", "", ""

    if not kind and _EXPLICIT_DATE_IN_Q_RE.search(original):
        return "", "", "", "", "", ""

    bare_current = _REFERENT_STRIP_RE.sub("", original)
    bare_implicit = _IMPLICIT_SLOT_STRIP_RE.sub("", bare_current)
    rem_len = _substantive_chars_len(bare_implicit)

    valid_users = [
        prev.strip(" ，,。！？!?")
        for prev in user_contents[-2:]
        if not _BARE_CLOSING_OR_ACK_RE.fullmatch(prev.strip())
        and _substantive_chars_len(_REFERENT_STRIP_RE.sub("", prev.strip())) >= 4
    ]
    valid_ks = []
    for k_msg in assistant_contents[-2:]:
        clauses = [c.strip() for c in re.findall(r"[^。！？!?\n]+[。！？!?]?", k_msg) if c.strip()]
        chosen_k = clauses[-1] if (reply_to_question and k_msg == last_reply and clauses) else k_msg.strip()
        if (
            not _BARE_CLOSING_OR_ACK_RE.fullmatch(chosen_k)
            and not _GENERIC_K_PROMPT_RE.search(chosen_k)
            and _substantive_chars_len(_REFERENT_STRIP_RE.sub("", chosen_k)) >= 4
        ):
            valid_ks.append(chosen_k[:140])

    if not valid_users and not valid_ks:
        return "", "", "", "", "", ""

    if not kind:
        is_pure_slot = rem_len <= 1
        is_modifier_slot = has_modifier and rem_len <= 4 and not _is_novel_self_contained_entity(bare_implicit, (*valid_users, *valid_ks))
        is_overlap_short_slot = (
            2 <= rem_len <= 4
            and _substantive_chars_len(original) <= 8
            and any(bare_implicit in turn for turn in (*valid_users, *valid_ks))
        )
        if not (is_pure_slot or is_modifier_slot or is_overlap_short_slot):
            if _substantive_chars_len(bare_current) >= 8:
                return "", "", "", "", "", ""
            if not (_IMPLICIT_BACKREF_RE.search(original) or _ACK_LEAD_RE.search(original)) or rem_len >= 4:
                return "", "", "", "", "", ""
    else:
        if _substantive_chars_len(bare_current) >= 8 or (
            rem_len >= 2 and _is_novel_self_contained_entity(bare_implicit, (*valid_users, *valid_ks))
        ):
            return "", "", "", "", "", ""

    from .recall import _word_query_terms

    modifier_chars = re.sub(r"[\s\W_]+", "", bare_implicit)
    user_cand = _choose_candidate_by_modifier(modifier_chars, valid_users)[:140]
    k_cand = _choose_candidate_by_modifier(modifier_chars, valid_ks)[:140]

    referent = ""
    source_tag = ""
    if user_cand and k_cand:
        if modifier_chars and len(modifier_chars) >= 2:
            k_has_mod = modifier_chars in k_cand
            u_has_mod = modifier_chars in user_cand
            if k_has_mod and not u_has_mod:
                referent, source_tag = k_cand, "assistant"
            elif u_has_mod and not k_has_mod:
                referent, source_tag = user_cand, "user"
        if not referent:
            u_terms = set(_word_query_terms(user_cand))
            k_terms = set(_word_query_terms(k_cand))
            k_novel = k_terms - u_terms
            if not k_novel or _GENERIC_K_PROMPT_RE.search(last_reply):
                referent, source_tag = user_cand, "user"
            elif u_terms and k_terms and (u_terms & k_terms):
                referent = f"{user_cand} {k_cand}"[:180].strip()
                source_tag = "both"
            else:
                # Assistant's immediately preceding turn introduced a distinct object.
                referent, source_tag = k_cand, "assistant"
    elif user_cand:
        referent, source_tag = user_cand, "user"
    elif k_cand:
        referent, source_tag = k_cand, "assistant"

    if not referent:
        return "", "", "", "", "", ""
    anchored_ref = _affirmative_anchor(referent)[:120] or referent
    resolved = f"{referent} {original}".strip()[:220]
    anchored_query = f"{anchored_ref} {original}".strip()[:220]
    return referent, source_tag, resolved, anchored_query, "", ""


def _extract_all_time_expressions(text: str, reference_date: date) -> tuple[str, ...]:
    from .recall_routing import route_recall_query

    found: list[str] = []
    probe = text
    for _ in range(4):
        hints = route_recall_query(probe, reference_date=reference_date) if probe.strip() else None
        if not hints or not hints.time_expressions:
            break
        progressed = False
        for expr in hints.time_expressions:
            if expr and expr in probe:
                found.append(expr)
                probe = probe.replace(expr, " ", 1)
                progressed = True
        if not progressed:
            break
    return tuple(found)


def _detect_turn_correction(
    original: str,
    user_contents: Sequence[str],
    *,
    reference_date: date | None,
    reply_to_question: bool,
) -> tuple[str, str]:
    if reply_to_question or not user_contents or len(original) > 36 or not _CORRECTION_CUE_RE.search(original):
        return "", ""
    ref = reference_date or date.today()
    curr_exprs = _extract_all_time_expressions(original, ref)
    stripped_curr = original
    for expr in curr_exprs:
        stripped_curr = stripped_curr.replace(expr, "")
    stripped_curr = _CORRECTION_STRIP_RE.sub("", stripped_curr)
    if len(stripped_curr) >= 4:
        return "", ""
    for prev in reversed(list(user_contents)[-3:]):
        prev_exprs = _extract_all_time_expressions(prev, ref)
        stripped_prev = prev
        for expr in prev_exprs:
            stripped_prev = stripped_prev.replace(expr, "")
        if len(_CORRECTION_STRIP_RE.sub("", stripped_prev)) < 4:
            continue
        topic = stripped_prev.strip(" \t\r\n，,。！？!?~～；;：:")
        if len(re.sub(r"[\s\W_]+", "", topic)) < 4:
            continue
        inherited_topic = topic[:120]
        if curr_exprs:
            target_expr = curr_exprs[-1]
            revision_prefix = f"好像是{target_expr}" if _APPROX_CUE_RE.search(original) else target_expr
        elif re.search(r"更早|往前|再早|早一点|之前", original):
            revision_prefix = "更早之前"
        else:
            revision_prefix = ""
        effective = f"{revision_prefix} {inherited_topic}".strip()
        return inherited_topic, effective
    return "", ""



@dataclass(frozen=True)
class RecallQueryEnvelope:
    original_text: str
    variants: tuple[str, ...] = ()
    reference_kind: str = ""
    recent_message_count: int = 0
    recent_user_turn_count: int = 0
    context_text: str = ""
    support_text: str = ""
    reply_to_question: bool = False
    inherited_topic: str = ""
    effective_query: str = ""
    is_turn_correction: bool = False
    inherited_referent: str = ""
    referent_source: str = ""
    referent_resolved_query: str = ""
    referent_anchored_query: str = ""
    topic_reset_query: str = ""
    corrected_old_entity: str = ""
    corrected_new_entity: str = ""

    @property
    def used_recent_context(self) -> bool:
        return bool(self.variants or self.context_text)

    def safe_observation(self) -> dict[str, object]:
        return {
            "used_recent_context": self.used_recent_context,
            "reference_kind": self.reference_kind,
            "variant_count": len(self.variants),
            "recent_message_count": self.recent_message_count,
            "recent_user_turn_count": self.recent_user_turn_count,
            "support_basis": "reply_to_visible_turn" if self.reply_to_question else "current_and_recent_user_messages",
            "is_turn_correction": self.is_turn_correction,
            "has_inherited_referent": bool(self.inherited_referent),
            "referent_source": self.referent_source,
        }


def reference_kind(text: str) -> str:
    clean = str(text or "").strip()
    for kind, pattern in _REFERENCE_PATTERNS:
        if pattern.search(clean):
            return kind
    return ""


def build_recall_query_envelope(
    query_text: str,
    recent_messages: Sequence[ConversationMessage] = (),
    *,
    reference_date: date | None = None,
) -> RecallQueryEnvelope:
    """Keep a bounded recent context without guessing intent from keywords."""

    original = str(query_text or "").strip()
    if not original:
        raise ValueError("recall query text must not be empty")
    kind = reference_kind(original)
    if not recent_messages:
        topic_reset_query = _extract_topic_reset_query(original)
        inherited_referent, referent_source, referent_resolved_query, referent_anchored_query, corrected_old, corrected_new = (
            ("", "", "", "", "", "")
            if topic_reset_query
            else _resolve_referent_followup(original, kind, (), (), False)
        )
        return RecallQueryEnvelope(
            original_text=original,
            reference_kind=kind,
            inherited_referent=inherited_referent,
            referent_source=referent_source,
            referent_resolved_query=referent_resolved_query,
            referent_anchored_query=referent_anchored_query,
            topic_reset_query=topic_reset_query,
            corrected_old_entity=corrected_old,
            corrected_new_entity=corrected_new,
        )

    labels = DIALOGUE_NAMES
    lines: list[str] = []
    user_lines: list[str] = []
    user_contents: list[str] = []
    assistant_contents: list[str] = []
    user_turns = 0
    last_reply = ""
    ordinary = _trim_at_closing_boundary([
        m for m in recent_messages if m.role in labels and
        (m.source_kind == 'chat' or (kind and m == recent_messages[-1] and m.role == 'assistant'))
    ][-4:])
    if not ordinary:
        ordinary_all = [m for m in recent_messages if m.role in labels][-1:]
        ordinary = ordinary_all if ordinary_all else []
    for message in ordinary:
        content = sanitize_archive_text(message.content, limit=max(1, len(message.content)))
        if not content:
            continue
        lines.append(f"{labels[message.role]}：{content}")
        if message.role == "user":
            user_turns += 1
            user_lines.append(f"人类伙伴：{content}")
            user_contents.append(content)
        else:
            assistant_contents.append(content)
            if message is recent_messages[-1]:
                last_reply = content
    if not lines:
        topic_reset_query = _extract_topic_reset_query(original)
        inherited_referent, referent_source, referent_resolved_query, referent_anchored_query, corrected_old, corrected_new = (
            ("", "", "", "", "", "")
            if topic_reset_query
            else _resolve_referent_followup(original, kind, (), (), False)
        )
        return RecallQueryEnvelope(
            original_text=original,
            reference_kind=kind,
            inherited_referent=inherited_referent,
            referent_source=referent_source,
            referent_resolved_query=referent_resolved_query,
            referent_anchored_query=referent_anchored_query,
            topic_reset_query=topic_reset_query,
            corrected_old_entity=corrected_old,
            corrected_new_entity=corrected_new,
        )

    support = user_lines
    reply_to_question = False
    if kind and last_reply:
        # The nearest spoken sentence supplies the referent alongside recent user
        # object anchors, even when AI preceded his question with unrelated talk.
        clauses = re.findall(r'[^。！？!?\n]+[。！？!?]?', last_reply)
        if clauses and clauses[-1].strip().endswith(('？', '?')):
            support = [*user_lines[-2:], f"AI：{clauses[-1].strip()}"]
            reply_to_question = True
    topic_reset_query = _extract_topic_reset_query(original)
    inherited_topic, effective_query = (
        ("", "")
        if topic_reset_query
        else _detect_turn_correction(
            original,
            user_contents,
            reference_date=reference_date,
            reply_to_question=reply_to_question,
        )
    )
    inherited_referent, referent_source, referent_resolved_query, referent_anchored_query, corrected_old, corrected_new = (
        ("", "", "", "", "", "")
        if (effective_query or topic_reset_query)
        else _resolve_referent_followup(
            original,
            kind,
            user_contents,
            assistant_contents,
            reply_to_question,
        )
    )
    if topic_reset_query:
        support = []
    elif inherited_referent and not kind and referent_source == "assistant" and assistant_contents and not reply_to_question:
        support = [*user_lines[-2:], *(f"AI：{c}" for c in assistant_contents[-2:])]
    if corrected_old and support:
        support = [
            _strip_old_entity(line, corrected_old) or line
            for line in support
        ]
    variant = sanitize_archive_text(
        f"当前问题：{original}\n上文指代线索：\n" + "\n".join(lines),
        limit=len(original) + sum(len(line) for line in lines) + 100,
    )
    return RecallQueryEnvelope(
        original_text=original,
        variants=(variant,) if (kind or inherited_referent) else (),
        reference_kind=kind,
        reply_to_question=reply_to_question,
        inherited_topic=inherited_topic,
        effective_query=effective_query,
        is_turn_correction=bool(effective_query),
        inherited_referent=inherited_referent,
        referent_source=referent_source,
        referent_resolved_query=referent_resolved_query,
        referent_anchored_query=referent_anchored_query,
        topic_reset_query=topic_reset_query,
        corrected_old_entity=corrected_old,
        corrected_new_entity=corrected_new,
        recent_message_count=len(lines),
        recent_user_turn_count=user_turns,
        context_text=variant,
        support_text=(sanitize_archive_text(
            f"当前问题：{original}\n上文：\n" + "\n".join(support),
            limit=len(original) + sum(len(line) for line in support) + 100) if support else ""),
    )


__all__ = [
    "RecallQueryEnvelope",
    "build_recall_query_envelope",
    "raw_followup_modifier_chars",
    "reference_kind",
]
