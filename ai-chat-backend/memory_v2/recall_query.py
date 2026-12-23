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


DIALOGUE_NAMES = {"user": "人类伙伴", "assistant": "K"}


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
        return RecallQueryEnvelope(original_text=original, reference_kind=kind)

    labels = DIALOGUE_NAMES
    lines: list[str] = []
    user_lines: list[str] = []
    user_contents: list[str] = []
    user_turns = 0
    last_reply = ""
    ordinary = [m for m in recent_messages if m.role in labels and
                (m.source_kind == 'chat' or (kind and m == recent_messages[-1] and m.role == 'assistant'))][-4:]
    for message in ordinary:
        content = sanitize_archive_text(message.content, limit=max(1, len(message.content)))
        if not content:
            continue
        lines.append(f"{labels[message.role]}：{content}")
        if message.role == "user":
            user_turns += 1
            user_lines.append(f"人类伙伴：{content}")
            user_contents.append(content)
        elif message is recent_messages[-1]:
            last_reply = content
    if not lines:
        return RecallQueryEnvelope(original_text=original, reference_kind=kind)

    support = user_lines
    reply_to_question = False
    if kind and last_reply:
        # The nearest spoken sentence supplies the referent, even when K
        # preceded his question with unrelated observations.
        clauses = re.findall(r'[^。！？!?\n]+[。！？!?]?', last_reply)
        if clauses and clauses[-1].strip().endswith(('？', '?')):
            support = [f"K：{clauses[-1].strip()}"]
            reply_to_question = True
    inherited_topic, effective_query = _detect_turn_correction(
        original,
        user_contents,
        reference_date=reference_date,
        reply_to_question=reply_to_question,
    )
    variant = sanitize_archive_text(
        f"当前问题：{original}\n上文指代线索：\n" + "\n".join(lines),
        limit=len(original) + sum(len(line) for line in lines) + 100,
    )
    return RecallQueryEnvelope(
        original_text=original,
        variants=(variant,) if kind else (),
        reference_kind=kind,
        reply_to_question=reply_to_question,
        inherited_topic=inherited_topic,
        effective_query=effective_query,
        is_turn_correction=bool(effective_query),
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
    "reference_kind",
]
