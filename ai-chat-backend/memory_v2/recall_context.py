"""Strictly bounded, attributed context projection for shadow recall."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal, Sequence

from behavior_scheduler.bookshelf_search import sanitize_archive_text

from .recall import RecallDocument, RecallHit, RecallResult
from .process_reading import ReadingPoint, occurrence_key, representative_points
from .recall_presentation import select_unseen_sections, visible_legacy_event_ids
from .recall_evidence import (
    RecallEvidenceBundle,
    render_recall_evidence_for_context,
    visible_evidence_sources,
)


RecallPerspective = Literal["canonical", "k_second_person"]


@dataclass(frozen=True)
class RecallContextPolicy:
    max_hits: int = 20
    max_cognition_hits: int = 3
    max_summary_chars: int = 48_000
    max_evidence_chars: int = 1_100
    max_total_chars: int = 50_000
    require_query_support: bool = True
    inline_original_images: bool = False
    private_dialogue: bool = False

    def __post_init__(self) -> None:
        if not 1 <= self.max_hits <= 20:
            raise ValueError("recall context max_hits must be within 1..20")
        if not 1 <= self.max_cognition_hits <= 5:
            raise ValueError("max_cognition_hits must be within 1..5")
        if not 400 <= self.max_summary_chars <= 96_000:
            raise ValueError("recall context max_summary_chars must be within 400..96000")
        if not 0 <= self.max_evidence_chars <= 8_000:
            raise ValueError("recall context max_evidence_chars must be within 0..8000")
        if not 600 <= self.max_total_chars <= 100_000:
            raise ValueError("recall context max_total_chars must be within 600..100000")
        if self.max_summary_chars > self.max_total_chars:
            raise ValueError("summary budget cannot exceed total budget")


@dataclass(frozen=True)
class RecallContextProjection:
    text: str
    rendered_hit_count: int
    rendered_layers: tuple[str, ...]
    rendered_documents: tuple[tuple[str, str], ...]
    evidence_included: bool
    truncated: bool
    hard_char_limit: int
    rendered_event_ids: tuple[str, ...] = ()
    rendered_event_documents: tuple[RecallDocument, ...] = ()
    echo_event_ids: tuple[str, ...] | None = None
    recollection_keys: tuple[str, ...] = ()
    rendered_source_message_ids: tuple[str, ...] = ()
    rendered_anchor_message_ids: tuple[str, ...] = ()
    routed_materials: tuple = ()

    def safe_observation(self) -> dict[str, object]:
        return {
            "rendered_hit_count": self.rendered_hit_count,
            "rendered_layers": list(self.rendered_layers),
            "evidence_included": self.evidence_included,
            "rendered_chars": len(self.text),
            "truncated": self.truncated,
            "hard_char_limit": self.hard_char_limit,
        }


_LAYER_LABELS = {
    "event": "事件记录",
    "period": "时期事实",
    "conversation": "原始对话命中",
    "cognition": "认知记录",
    "legacy": "旧记忆印象，未按 V2 重新核验",
}
_DOMAIN_LABELS = {
    "self": "你自己",
    "other": "他人",
    "world": "外部事实",
}
_KIND_LABELS = {
    "fact": "事实记录",
    "self_reflection": "自我认识",
    "interpretation": "主观理解",
    "theory": "理论",
    "agreement": "约定",
    "preference": "偏好",
}


def _entity_label(entity_id: str, perspective: RecallPerspective) -> str:
    labels = {
        "k": "你" if perspective == "k_second_person" else "AI",
        "human": "人类伙伴",
        "shared": "AI 与人类伙伴",
        "unknown": "未标注主体",
    }
    return labels.get(entity_id, entity_id)


def _reliability(confidence: float) -> str:
    if confidence >= 0.85:
        return "来源可靠"
    if confidence >= 0.65:
        return "可靠度中等"
    return "可靠度较低"


def _human_date(value: str) -> str:
    text = str(value or "").strip()
    try:
        parsed = date.fromisoformat(text[:10])
    except ValueError:
        return text or "时间未标注"
    return f"{parsed.year}年{parsed.month}月{parsed.day}日"


def _date_label(hit: RecallHit) -> str:
    start = hit.document.date_from or hit.document.active_date_from
    end = hit.document.date_to or hit.document.active_date_to
    if not start:
        return "时间未标注"
    return _human_date(start) if not end or start == end else f"{_human_date(start)}至{_human_date(end)}"



def _normalize_derived_text(value: str, perspective: RecallPerspective) -> str:
    """Normalize model-derived aliases without altering source quotations."""

    from .perspective import render_aliases
    return render_aliases(value, k_second_person=perspective == "k_second_person")


def _hit_text(hit: RecallHit) -> str:
    document = hit.document
    if document.source_layer == "conversation":
        return "原始对话窗已命中；正文仅在下方来源展开中出现。"
    if document.display_text:
        value = document.display_text
    elif document.source_layer == "event" and len(document.summaries) > 3:
        terms = tuple(term.casefold() for term in hit.matched_terms if term)
        best_index = max(
            range(len(document.summaries)),
            key=lambda index: (
                sum(
                    term in document.summaries[index].casefold()
                    for term in terms
                ),
                -index,
            ),
        )
        representative_indexes = tuple(
            dict.fromkeys((0, best_index, len(document.summaries) - 1))
        )
        value = "；".join(
            document.summaries[index] for index in representative_indexes
        )
    else:
        value = "；".join(document.summaries)
    # Cognition units include the matching theme and its qualifiers. Their
    # admission is atomic below; sanitation must not silently cut their tail.
    return sanitize_archive_text(value, limit=max(1, len(value)))


def select_summary_hits(hits, *, max_hits, max_cognition_hits=3, require_query_support=True):
    """Keep relevant groups in rank order; zero is valid, no percentile/cliff."""
    from .recall_admission import has_recall_support
    selected, cognition = [], 0
    for rank, hit in enumerate(hits, 1):
        layer = hit.document.source_layer
        if layer == 'conversation' or (require_query_support and not has_recall_support(hit)):
            continue
        if layer == 'cognition' and cognition >= max_cognition_hits:
            continue
        selected.append((rank, hit))
        cognition += layer == 'cognition'
        if len(selected) >= max_hits:
            break
    return tuple(selected)


def _truncate_natural_text(value: str, limit: int) -> tuple[str, bool]:
    text = str(value or "").strip()
    if limit <= 0:
        return "", bool(text)
    if len(text) <= limit:
        return text, False
    search_limit = max(1, limit - 1)
    boundary = max(
        (text.rfind(mark, 0, search_limit) for mark in ("\n", "。", "！", "？", "；", ". ", "! ", "? ")),
        default=-1,
    )
    if boundary >= max(16, int(limit * 0.35)):
        suffix = 1 if text[boundary:boundary + 1] in "。！？；\n" else 0
        return text[:boundary + suffix].rstrip() + "…", True
    return text[:search_limit].rstrip(" `#*_，,、:：；;") + "…", True


def _render_hit_with_points(
    hit: RecallHit,
    rank: int,
    *,
    perspective: RecallPerspective,
    max_chars: int,
    max_family_samples: int | None = None,
    excluded_event_ids: frozenset[str] | set[str] = frozenset(),
) -> tuple[str, bool, tuple[ReadingPoint, ...]]:
    document = hit.document
    points = representative_points(hit)
    if points:
        points = tuple(point for point in points if point.node.event_id not in excluded_event_ids)
        if not points:
            return '', False, ()
        prefix = "- 你记得的经过：\n" if perspective == "k_second_person" else "- 有来源的经过：\n"
        if document.confidence < 0.65:
            prefix += "（这段来源的把握较低）\n"
        body, truncated, visible = _render_process_body(
            hit, points, max(0, max_chars - len(prefix)), perspective)
        return prefix + body, truncated, visible
    body = _normalize_derived_text(_hit_text(hit), perspective)
    if perspective == "k_second_person":
        when = _date_label(hit)
        if document.source_layer == "period":
            prefix = f"- {when}那段时间，你大致记得：\n"
        elif document.source_layer == "cognition":
            prefix = f"- 你在{when}前后形成的一项认识：\n"
        elif document.display_text:
            prefix = f"- {when}，你记得：\n"
        else:
            prefix = f"- {when}，你知道当时发生过：\n"
        if document.confidence < 0.65:
            prefix = prefix.rstrip("\n") + "（这段来源的把握较低）\n"
        if not document.recurrence_samples:
            return prefix + body, False, ()
        allowed_body = max(0, max_chars - len(prefix))
        body, truncated, nodes = _bounded_hit_body(document, body, allowed_body, perspective, max_samples=max_family_samples)
        if document.recurrence_samples and not body:
            return '', True, ()
        return prefix + body, truncated, tuple(ReadingPoint(document, node, "同类经历代表", "recurrence") for node in nodes)

    source_label = _LAYER_LABELS.get(document.source_layer, document.source_layer)
    notes = [_reliability(document.confidence)]
    if document.subject_ids:
        notes.append(
            "涉及"
            + "、".join(
                _entity_label(entity_id, perspective)
                for entity_id in document.subject_ids
            )
        )
    if document.source_layer == "cognition":
        if document.knower_ids:
            notes.append(
                "由"
                + "、".join(
                    _entity_label(entity_id, perspective)
                    for entity_id in document.knower_ids
                )
                + "形成"
            )
        if document.facets:
            notes.append(f"关于{_DOMAIN_LABELS.get(document.facets[0], document.facets[0])}")
        if len(document.facets) > 1:
            notes.append(f"属于{_KIND_LABELS.get(document.facets[1], document.facets[1])}")
    prefix = f"- {_date_label(hit)}的{source_label}（" + "；".join(notes) + "）：\n"
    if not document.recurrence_samples:
        return prefix + body, False, ()
    allowed_body = max(0, max_chars - len(prefix))
    body, truncated, nodes = _bounded_hit_body(document, body, allowed_body, perspective, max_samples=max_family_samples)
    if document.recurrence_samples and not body:
        return '', True, ()
    return prefix + body, truncated, tuple(ReadingPoint(document, node, "同类经历代表", "recurrence") for node in nodes)


def _render_process_body(hit, points, limit, perspective):
    """A selected box is complete; the enclosing budget drops whole groups."""
    from .formal_box_policy import VERSION
    from .state_changes import render as render_progress
    lines = []
    if hit.document.display_text:
        text = sanitize_archive_text(hit.document.display_text, limit=max(1, len(hit.document.display_text)))
        lines.append(('你当时写下的回忆：『' if perspective == 'k_second_person'
                      else 'AI当时写下的回忆：『') + text + '』')
    for point in points:
        node = point.node
        if (node.summary_contract == VERSION or occurrence_key(node)[0] != 0
                or node.temporal_basis == 'contemporaneous_report'):
            when = _human_date(node.reported_at) + '记录'
        else:
            when = _human_date(node.occurred_at)
            if node.reported_at[:10] and node.reported_at[:10] != node.occurred_at[:10]:
                when += '（' + _human_date(node.reported_at) + '提起）'
        text = sanitize_archive_text(node.summary, limit=max(1, len(node.summary)))
        progress = render_progress(node.state_changes)
        body = '\n'.join(x for x in (text, progress) if x)
        if body:
            lines.append(when + '，当时的记述：『' + body + '』')
    return '\n'.join(lines), False, tuple(points)


def project_reading_record(hit: RecallHit, *, max_chars: int = 1_200):
    """Canonical text and actually visible points for read-only consumers."""
    if representative_points(hit):
        text, cut, points = _render_hit_with_points(
            hit, 1, perspective="canonical", max_chars=max_chars)
        return (text if points else ""), cut, points
    if hit.document.recurrence_samples:
        return _render_hit_with_points(hit, 1, perspective="canonical", max_chars=max_chars)
    raw = hit.document.display_text or "\n".join(hit.document.summaries)
    return sanitize_archive_text(raw, limit=max(1, len(raw))), False, ()


def render_reading_record(hit: RecallHit, *, max_chars: int = 1_200) -> str:
    """Canonical record text for read-only consumers, not a new chat contract."""
    return project_reading_record(hit, max_chars=max_chars)[0]


def _render_hit(hit, rank, *, perspective, max_chars):
    """Keep the original two-value rendering contract for existing consumers."""
    text, shortened, _ = _render_hit_with_points(
        hit, rank, perspective=perspective, max_chars=max_chars)
    return text, shortened


def _bounded_hit_body(document, body, limit, perspective, *, max_samples=None):
    """Fit whole family representatives; a prefix is not an event's meaning."""
    if not document.recurrence_samples:
        text, cut = _truncate_natural_text(body, limit)
        return text, cut, ()
    heading = body.split('\n', 1)[0]
    lines = [heading]
    shortened = False
    visible = []
    for i, (when, impression) in enumerate(document.recurrence_samples):
        if max_samples is not None and len(lines) - 1 >= max_samples:
            shortened = True
            continue
        prefix = when + '：'
        preview = _normalize_derived_text(impression, perspective)
        if not preview or len('\n'.join((*lines, prefix + preview))) > limit:
            shortened = True
            continue
        lines.append(prefix + preview)
        if i < len(document.recurrence_sample_nodes):
            visible.extend(node for node in document.recurrence_sample_nodes[i]
                           if node.event_id in document.event_ids)
    return ('\n'.join(lines) if len(lines) > 1 else ''), shortened, tuple(visible)


def _summary_blocks(hits, policy, perspective, heading, seen_recollections=()):
    """Keep whole groups in rank order, including complete selected nodes."""
    from .recollection_projection import select_impression
    blocks, seen, used, omitted = [], set(), len(heading), False
    seen_sections = set()
    seen_impressions = set(seen_recollections)
    keys_by_rank = {}
    priority = []
    for layer in ('event', 'cognition'):
        first = next((item for item in hits if item[1].document.source_layer == layer), None)
        if first:
            priority.append(first)
    reserved = {rank for rank, _ in priority}
    for rank, hit in (*priority, *(item for item in hits if item[0] not in reserved)):
        if (not representative_points(hit) and hit.document.event_ids
                and set(hit.document.event_ids).issubset(seen)):
            continue
        hit, section_keys = select_unseen_sections(hit, seen_sections)
        if hit is None:
            continue
        hit, impression_keys = select_impression(hit, seen_impressions)
        size = len(hit.document.display_text) + sum(len(x) for x in hit.document.summaries) + 10_000
        block, cut, points = _render_hit_with_points(
            hit, rank, perspective=perspective, max_chars=size, excluded_event_ids=seen)
        if not block:
            continue
        if representative_points(hit) and not points:
            omitted = True
            continue
        if used + 2 + len(block) > policy.max_summary_chars:
            omitted = True
            continue
        blocks.append((rank, hit, block, cut, points))
        used += 2 + len(block)
        seen.update(point.node.event_id for point in points)
        seen.update(visible_legacy_event_ids(hit.document, block,
                    lambda text: _normalize_derived_text(sanitize_archive_text(text, limit=8_000), perspective)))
        seen_sections.update(section_keys)
        seen_impressions.update(impression_keys)
        keys_by_rank[rank] = impression_keys
    return tuple(sorted(blocks, key=lambda item: item[0])), omitted, keys_by_rank


def build_recall_context(
    result: RecallResult,
    evidence: RecallEvidenceBundle,
    *,
    policy: RecallContextPolicy | None = None,
    perspective: RecallPerspective = "k_second_person",
    seen_recollections: Sequence[str] = (),
    sources_only: bool = False,
) -> RecallContextProjection:
    """Render facts, provenance and reliability without response instructions."""

    if perspective not in {"canonical", "k_second_person"}:
        raise ValueError("recall context perspective is invalid")
    selected_policy = policy or RecallContextPolicy()
    if not result.hits:
        return RecallContextProjection(
            text="",
            rendered_hit_count=0,
            rendered_layers=(),
            rendered_documents=(),
            evidence_included=False,
            truncated=False,
            hard_char_limit=selected_policy.max_total_chars,
        )

    lines = [
        "[你想起的相关经历｜本轮只呈现与眼前内容最相关的部分]"
        if perspective == "k_second_person"
        else "[相关历史材料｜本轮自动筛选，不代表全部历史]"
    ]
    rendered_layers: list[str] = []
    rendered_documents: list[tuple[str, str]] = []
    rendered_event_ids: list[str] = []
    rendered_event_documents: list[RecallDocument] = []
    echo_event_ids: list[str] = []
    recollection_keys: list[str] = []
    rendered_source_message_ids: list[str] = []
    selected = () if sources_only else select_summary_hits(
        result.hits,
        max_hits=selected_policy.max_hits,
        max_cognition_hits=selected_policy.max_cognition_hits,
        require_query_support=selected_policy.require_query_support,
    )
    blocks, summary_truncated, keys_by_rank = _summary_blocks(
        selected, selected_policy, perspective, lines[0], seen_recollections)
    for retrieval_rank, hit, block, hit_truncated, visible_points in blocks:
        if representative_points(hit) and not visible_points:
            summary_truncated = True
            continue
        projected = "\n\n".join((*lines, block))
        if len(projected) > selected_policy.max_summary_chars:
            summary_truncated = True
            break
        lines.append(block)
        # Attachments follow only accepted, actually rendered source material.
        # A thread may contain many hidden nodes; its full source union is not
        # the set of messages selected for this read.
        if visible_points:
            rendered_source_message_ids.extend(
                mid for point in visible_points for mid in point.node.source_message_ids)
        elif not hit.document.event_nodes and not hit.document.recurrence_members:
            if hit.document.source_layer != "event" or len(hit.document.event_ids) <= 1:
                rendered_source_message_ids.extend(hit.document.source_message_ids)
        recollection_keys.extend(keys_by_rank.get(retrieval_rank, ()))
        if hit.document.source_layer == "event":
            rendered_event_documents.append(hit.document)
            # Track the nodes actually visible after representative selection
            # and character limits; a thread's hidden tail is not a recalled event.
            if visible_points:
                rendered_event_ids.extend(p.node.event_id for p in visible_points)
                echo_event_ids.extend(p.node.event_id for p in visible_points if p.relation != 'candidate')
                for point in visible_points:
                    if point.document.document_id != hit.document.document_id:
                        identity = (point.document.source_layer, point.document.document_id)
                        if identity not in rendered_documents:
                            rendered_documents.append(identity)
                            rendered_event_documents.append(point.document)
            else:
                exact_visible = visible_legacy_event_ids(hit.document, block,
                    lambda text: _normalize_derived_text(sanitize_archive_text(text, limit=8_000), perspective))
                rendered_event_ids.extend(exact_visible)
                echo_event_ids.extend(exact_visible)
        summary_truncated = summary_truncated or hit_truncated
        rendered_layers.append(hit.document.source_layer)
        rendered_documents.append(
            (hit.document.source_layer, hit.document.document_id)
        )
    summary = "\n\n".join(lines) if rendered_layers else ""

    evidence_source_offsets: list[tuple[str, int, bool]] = []
    rendered_anchor_message_ids = ()
    evidence_text = render_recall_evidence_for_context(
        evidence,
        perspective=perspective,
        source_offsets=evidence_source_offsets,
    )
    evidence_included = bool(evidence_text and selected_policy.max_evidence_chars)
    evidence_truncated = False
    if evidence_included:
        separator_chars = 2 if summary else 0
        remaining = max(
            0,
            selected_policy.max_total_chars - len(summary) - separator_chars,
        )
        evidence_budget = min(selected_policy.max_evidence_chars, remaining)
        if len(evidence_text) > evidence_budget:
            evidence_truncated = True
            evidence_text, _ = _truncate_natural_text(evidence_text, evidence_budget)
        if evidence_text:
            visible_ids, rendered_anchor_message_ids = visible_evidence_sources(
                evidence_source_offsets, evidence_text)
            rendered_source_message_ids.extend(visible_ids)
            if sources_only:
                rendered_documents.extend(('original', mid) for mid in visible_ids)
                rendered_layers.extend('original' for _ in visible_ids)
            summary += ("\n\n" if summary else "") + evidence_text
        else:
            evidence_included = False

    total_truncated = summary_truncated or evidence_truncated or evidence.truncated
    if len(summary) > selected_policy.max_total_chars:
        total_truncated = True
        summary, _ = _truncate_natural_text(summary, selected_policy.max_total_chars)
    return RecallContextProjection(
        text=summary,
        rendered_hit_count=len(rendered_layers),
        rendered_layers=tuple(rendered_layers),
        rendered_documents=tuple(rendered_documents),
        evidence_included=evidence_included,
        truncated=total_truncated,
        hard_char_limit=selected_policy.max_total_chars,
        rendered_event_ids=tuple(dict.fromkeys(rendered_event_ids)),
        rendered_event_documents=tuple(rendered_event_documents),
        echo_event_ids=tuple(dict.fromkeys(echo_event_ids)),
        recollection_keys=tuple(dict.fromkeys(recollection_keys)),
        rendered_source_message_ids=tuple(dict.fromkeys(rendered_source_message_ids)),
        rendered_anchor_message_ids=rendered_anchor_message_ids,
        routed_materials=tuple(('original', mid, (mid,), ()) for mid in dict.fromkeys(rendered_source_message_ids))
                         if sources_only else (),
    )


__all__ = [
    "RecallContextPolicy",
    "RecallContextProjection",
    "RecallPerspective",
    "build_recall_context",
    "select_summary_hits",
]
