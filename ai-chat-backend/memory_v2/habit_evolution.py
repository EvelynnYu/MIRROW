"""Minimal past-vs-present comparison reader across dated events and cognition."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
import re
from statistics import median
from zoneinfo import ZoneInfo

from time_utils import TIMEZONE
from .continuation_content import content_terms
from .material_readers import Material
from .recall import EventRecallIndex, _normalized, _term_matches, _word_overlap, _word_query_terms
from .source_time import instant

_PAST_CUE_RE = re.compile(r"以前|过去|早先|从前|原本|原先|当初|最早|一开始|年轻时|小时候|早年")
_PRESENT_CUE_RE = re.compile(r"现在|如今|近期|最近|目前|眼下|后来|近来")
_SPAN_CUE_RE = re.compile(r"这么些年|这些年|这么多年|近些年|几年来|一路下来|一直以来的|前后")
_EVOLUTION_CUE_RE = re.compile(r"变化|变了|改变|演进|走势|对比|对照|不同|不一样|差别|区别")
_HABIT_TOPIC_CUE_RE = re.compile(r"习惯|口味|喜好|偏好|作息|风格|爱[喝吃看玩听]")
_TOPIC_STRIP_RE = re.compile(
    r"我(?:们)?|你(?:们)?|他(?:们)?|她(?:们)?|"
    r"这么些年|这些年|这么多年|近些年|几年来|一路下来|一直以来的|前后|"
    r"以前|过去|早先|从前|原本|原先|当初|最早|一开始|年轻时|小时候|早年|"
    r"现在|如今|近期|最近|目前|眼下|后来|近来|"
    r"习惯|变化|变了|改变|演进|走势|对比|对照|不同|不一样|差别|区别|饮食|态度|"
    r"有什么|有没有|什么|怎么|怎么样|怎样|哪些|哪里|是不是|一直|总是|平时|"
    r"[和跟与对向把被的了着过吗呢啊呀吧哦嗯？?。，,！!；;\s]+"
)


def is_habit_evolution_query(text: str) -> bool:
    """Return True when the query asks to compare an earlier vs current habit or preference."""
    clean = str(text or "").strip()
    if not clean:
        return False
    if _PAST_CUE_RE.search(clean) and _PRESENT_CUE_RE.search(clean):
        return bool(_EVOLUTION_CUE_RE.search(clean) or _HABIT_TOPIC_CUE_RE.search(clean))
    return bool(
        (_PAST_CUE_RE.search(clean) or _PRESENT_CUE_RE.search(clean) or _SPAN_CUE_RE.search(clean))
        and (_HABIT_TOPIC_CUE_RE.search(clean) or _SPAN_CUE_RE.search(clean))
        and _EVOLUTION_CUE_RE.search(clean)
    )


def _extract_evolution_topic(text: str) -> str:
    topic = _TOPIC_STRIP_RE.sub(" ", str(text or "")).strip()
    topic = re.sub(r"\s+", " ", topic).strip()
    return topic


def _doc_live_before(doc, live_by_mid: dict[str, object], before: datetime) -> bool:
    if not doc.source_message_ids:
        return True
    for mid in doc.source_message_ids:
        row = live_by_mid.get(mid)
        if row is None:
            continue
        try:
            if instant(row.timestamp) < before:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _format_event_material(doc) -> Material:
    day = doc.date_from or doc.active_date_from or ""
    if doc.event_nodes:
        body = " / ".join(node.summary.strip() for node in doc.event_nodes if node.summary.strip())
    else:
        body = doc.display_text.strip() or " / ".join(s.strip() for s in doc.summaries if s.strip())
    text = f"{day} · {body}".strip(" ·")
    return Material(
        "event",
        f"habit_event:{doc.document_id}",
        text,
        doc.source_message_ids,
        doc.event_ids,
    )


def _format_cognition_material(doc) -> Material:
    text = doc.display_text.strip() or "\n".join(s.strip() for s in doc.summaries if s.strip())
    return Material(
        "cognition",
        doc.document_id,
        text,
        doc.source_message_ids,
        doc.event_ids,
    )


def read_habit_evolution_materials(
    service,
    query,
    *,
    before: datetime,
    anchor,
    existing_event_ids: tuple[str, ...] = (),
    existing_doc_ids: tuple[tuple[str, str], ...] = (),
    existing_text: str = "",
    limit: int = 3,
) -> list[Material]:
    """Retrieve chronological earlier + recent evidence for past-vs-present habit comparison."""
    del anchor
    if limit < 1 or not is_habit_evolution_query(query.text):
        return []
    load_documents = getattr(getattr(service, "index", None), "load_documents", None)
    if not callable(load_documents):
        return []

    topic = _extract_evolution_topic(query.text)
    if len(_normalized(topic)) < 2:
        return []
    topic_terms = _word_query_terms(topic) or tuple(sorted(content_terms(topic)))
    if not topic_terms:
        return []

    base_query = replace(
        query,
        text=topic,
        variants=(),
        date_from="",
        date_to="",
        proximity_date="",
        requested_hours=(),
        required_report_hours=(),
        located_box_id="",
        use_event_dates=False,
    )
    all_docs = [
        doc for doc in load_documents()
        if doc.source_layer in {"event", "cognition"} and EventRecallIndex._matches_filters(doc, base_query)
    ]
    if not all_docs:
        return []

    select_fn = getattr(getattr(service, "semantic_index", None), "select", None)
    docs = list(all_docs)
    if len(all_docs) > 48:
        picked: list = []
        seen_pick_ids: set[str] = set()

        def _add_picks(items) -> None:
            for item in items:
                if item.document_id not in seen_pick_ids:
                    seen_pick_ids.add(item.document_id)
                    picked.append(item)
                    if len(picked) >= 48:
                        break

        if callable(select_fn):
            try:
                if topic != query.text:
                    _add_picks(select_fn(all_docs, replace(base_query, text=query.text), limit=24))
                _add_picks(select_fn(all_docs, base_query, limit=24))
            except (AttributeError, RuntimeError, ValueError):
                pass
        if len(picked) < 48:
            lex_docs = [
                doc for doc in all_docs
                if doc.document_id not in seen_pick_ids
                and any(_term_matches(term, doc.search_text or doc.semantic_text) for term in topic_terms if len(term) >= 2)
            ]
            _add_picks(lex_docs)
        docs = picked

    all_mids = tuple(dict.fromkeys(mid for doc in docs for mid in doc.source_message_ids))
    live_by_mid = (
        {row.message_id: row for row in service.source.read_message_ids(all_mids)}
        if all_mids
        else {}
    )
    verified = [doc for doc in docs if _doc_live_before(doc, live_by_mid, before)]
    if not verified:
        return []

    zone = ZoneInfo(TIMEZONE)
    texts = [doc.semantic_text or doc.display_text for doc in verified]
    score_fn = getattr(getattr(service, "semantic_index", None), "score", None)
    if callable(score_fn):
        full_scores = [float(s) for s in score_fn(query.text, texts)]
        topic_scores = [float(s) for s in score_fn(topic, texts)] if topic != query.text else full_scores
    else:
        full_scores = [0.0] * len(verified)
        topic_scores = [0.0] * len(verified)

    def _doc_day(doc) -> str:
        day = doc.date_from or doc.active_date_from or ""
        if not day and doc.event_nodes:
            ts = doc.event_nodes[0].occurred_at or doc.event_nodes[0].reported_at
            if ts:
                try:
                    day = instant(ts).astimezone(zone).date().isoformat()
                except (TypeError, ValueError):
                    day = ""
        return day

    supported_events: list[tuple[str, float, float, object]] = []
    supported_cognitions: list[tuple[float, float, object]] = []
    scored_events_all: list[tuple[str, float, float, bool, object]] = []
    for idx, doc in enumerate(verified):
        hay = doc.search_text or texts[idx]
        direct_hit = any(_term_matches(term, hay) for term in topic_terms if len(term) >= 2)
        fields = doc.search_fields or (texts[idx],)
        _, lex = _word_overlap(topic, fields, _normalized(hay), topic_terms)
        sem = max(full_scores[idx], topic_scores[idx])
        if doc.source_layer == "event":
            day = _doc_day(doc)
            scored_events_all.append((day, sem, lex, direct_hit, doc))
        if not (direct_hit or lex >= 0.18 or sem >= 0.43):
            continue
        if doc.source_layer == "event":
            supported_events.append((day, sem, lex, doc))
        else:
            supported_cognitions.append((sem, lex, doc))

    if supported_events and callable(score_fn):
        supported_events.sort(key=lambda item: (item[0], -item[1], item[3].document_id))
        earliest_day, _, _, _ = supported_events[0]
        try:
            earliest_d = date.fromisoformat(earliest_day)
        except ValueError:
            earliest_d = None
        if earliest_d is not None:
            has_much_later = False
            for day, _, _, _ in supported_events[1:]:
                try:
                    if (date.fromisoformat(day) - earliest_d).days >= 30:
                        has_much_later = True
                        break
                except ValueError:
                    continue
            if not has_much_later:
                _, _, _, earliest_doc = supported_events[0]
                earliest_text = (earliest_doc.semantic_text or earliest_doc.display_text).strip()
                if earliest_text:
                    anchor_pool = [item for item in scored_events_all if item[4].document_id != earliest_doc.document_id]
                    if len(all_docs) > 48 and callable(select_fn):
                        known_doc_ids = {item[4].document_id for item in anchor_pool} | {earliest_doc.document_id}
                        try:
                            extra = [
                                doc for doc in select_fn(all_docs, replace(base_query, text=earliest_text), limit=20)
                                if doc.source_layer == "event" and doc.document_id not in known_doc_ids
                            ]
                        except (AttributeError, RuntimeError, ValueError):
                            extra = []
                        if extra:
                            unseen_mids = tuple(
                                dict.fromkeys(
                                    mid
                                    for doc in extra
                                    for mid in doc.source_message_ids
                                    if mid not in live_by_mid
                                )
                            )
                            if unseen_mids:
                                live_by_mid.update(
                                    {row.message_id: row for row in service.source.read_message_ids(unseen_mids)}
                                )
                            for doc in extra:
                                if _doc_live_before(doc, live_by_mid, before):
                                    anchor_pool.append((_doc_day(doc), 0.0, 0.0, False, doc))
                    if anchor_pool:
                        anchor_texts = [
                            (item[4].semantic_text or item[4].display_text) for item in anchor_pool
                        ]
                        anchor_scores = [float(s) for s in score_fn(earliest_text, anchor_texts)]
                        med_anchor = median(anchor_scores)
                        cross_later: list[tuple[float, str, object]] = []
                        for (day, _sem, _lex, _dh, doc), a_sem in zip(anchor_pool, anchor_scores, strict=True):
                            if a_sem < max(0.45, med_anchor + 0.12):
                                continue
                            try:
                                if (date.fromisoformat(day) - earliest_d).days >= 30:
                                    cross_later.append((a_sem, day, doc))
                            except ValueError:
                                continue
                        if cross_later:
                            cross_later.sort(key=lambda item: (item[0], item[1]), reverse=True)
                            best_a_sem, best_day, best_doc = cross_later[0]
                            supported_events.append((best_day, best_a_sem, 0.0, best_doc))

    if not supported_events and not supported_cognitions:
        return []

    seen_eids = set(existing_event_ids)
    seen_docs = set(existing_doc_ids)

    def _already_rendered(doc) -> bool:
        if (doc.source_layer, doc.document_id) in seen_docs:
            return True
        if doc.event_ids and seen_eids.intersection(doc.event_ids):
            return True
        body = (doc.display_text or (doc.summaries[0] if doc.summaries else "")).strip()
        if body and body in existing_text:
            return True
        return False

    chosen: list[Material] = []
    supported_events.sort(key=lambda item: (item[0], -item[1], item[3].document_id))

    if supported_events:
        earliest_day, _, _, earliest_doc = supported_events[0]
        if not _already_rendered(earliest_doc):
            chosen.append(_format_event_material(earliest_doc))
            seen_eids.update(earliest_doc.event_ids)
            seen_docs.add((earliest_doc.source_layer, earliest_doc.document_id))

        later_candidates = [
            item for item in supported_events[1:]
            if item[3].document_id != earliest_doc.document_id
            and (item[0] > earliest_day or _normalized(item[3].semantic_text) != _normalized(earliest_doc.semantic_text))
        ]
        if later_candidates and len(chosen) < limit:
            # Prefer strongly relevant later evidence, breaking near-ties toward the newest date.
            later_candidates.sort(key=lambda item: (round(item[1] + 0.25 * item[2], 1), item[0]), reverse=True)
            best_later_day, best_later_sem, _, latest_doc = later_candidates[0]
            # Check if a fresher cognition already covers later_doc identically to avoid redundancy.
            cog_covers_latest = False
            if supported_cognitions:
                cog_doc = max(supported_cognitions, key=lambda c: (c[0], c[1]))[2]
                latest_norm = _normalized(latest_doc.semantic_text)
                cog_norm = _normalized(cog_doc.display_text or cog_doc.semantic_text)
                cog_covers_latest = bool(latest_norm and cog_norm and latest_norm in cog_norm)
            if not cog_covers_latest and not _already_rendered(latest_doc):
                chosen.append(_format_event_material(latest_doc))
                seen_eids.update(latest_doc.event_ids)
                seen_docs.add((latest_doc.source_layer, latest_doc.document_id))

    if supported_cognitions and len(chosen) < limit:
        supported_cognitions.sort(key=lambda item: (item[0], item[1]), reverse=True)
        _, _, top_cog = supported_cognitions[0]
        if not _already_rendered(top_cog):
            chosen.append(_format_cognition_material(top_cog))

    return chosen[:limit]
