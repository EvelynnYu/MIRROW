"""Bounded target-day fallback for explicit historical dates and unboxed days."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
import re
from zoneinfo import ZoneInfo

from behavior_scheduler.bookshelf_search import sanitize_archive_text
from time_utils import TIMEZONE
from .continuation_content import content_terms
from .material_readers import Material
from .material_routing import dated_comparison, matches_active_period
from .recall import EventRecallIndex, _normalized, _word_overlap, _word_query_terms
from .source_time import instant

_BULK_PRONOUN_RE = re.compile(r"我们|咱们|你们|他们")


def _speaker_hint(query_text: str) -> str:
    clean = _BULK_PRONOUN_RE.sub("", str(query_text or ""))
    has_user = "我" in clean
    has_assistant = "你" in clean
    if has_user and not has_assistant:
        return "user"
    if has_assistant and not has_user:
        return "assistant"
    return ""


def _local_stamp(timestamp: str, zone: ZoneInfo) -> datetime | None:
    if not timestamp:
        return None
    try:
        return instant(timestamp).astimezone(zone)
    except (TypeError, ValueError):
        return None


def _matches_period(timestamps: tuple[str, ...], day: str, period_hours: tuple[int, ...],
                    by_dialogue: bool, zone: ZoneInfo, *, allow_day_metadata: bool) -> bool:
    if not timestamps:
        return allow_day_metadata and not period_hours
    if not period_hours:
        if by_dialogue:
            return allow_day_metadata or any(
                (stamp := _local_stamp(ts, zone)) is not None and stamp.date().isoformat() == day
                for ts in timestamps
            )
        return any(
            (stamp := _local_stamp(ts, zone)) is not None and stamp.date().isoformat() == day
            for ts in timestamps
        )
    if by_dialogue:
        return any(matches_active_period(ts, day, period_hours) for ts in timestamps)
    return any(
        (stamp := _local_stamp(ts, zone)) is not None
        and stamp.date().isoformat() == day
        and stamp.hour in period_hours
        for ts in timestamps
    )


def _doc_timestamps(doc, live_rows) -> tuple[str, ...]:
    node_times = [
        ts
        for node in doc.event_nodes
        for ts in (node.occurred_at, node.reported_at)
        if ts
    ]
    row_times = [row.timestamp for row in live_rows if row.timestamp]
    return tuple(dict.fromkeys((*row_times, *node_times)))


def _event_candidates(
    service,
    query,
    *,
    day: str,
    before: datetime,
    anchor,
    period_hours: tuple[int, ...],
    by_dialogue: bool,
    existing_event_ids: set[str],
    comparison: str,
    speaker: str,
    limit: int,
    zone: ZoneInfo,
) -> tuple[list[Material], set[str]]:
    day_query = replace(
        query,
        date_from=day,
        date_to=day,
        date_basis=("active_date" if by_dialogue else "calendar_date"),
        located_box_id="",
        requested_hours=(),
        required_report_hours=(),
        use_event_dates=False,
    )
    covered_mids: set[str] = set()
    load_documents = getattr(getattr(service, "index", None), "load_documents", None)
    if not callable(load_documents):
        return [], covered_mids
    all_event_docs = [
        doc for doc in load_documents()
        if doc.source_layer == "event" and EventRecallIndex._matches_filters(doc, day_query)
    ]
    if not all_event_docs:
        return [], covered_mids

    all_mids = tuple(dict.fromkeys(mid for doc in all_event_docs for mid in doc.source_message_ids))
    live_by_mid = (
        {row.message_id: row for row in service.source.read_message_ids(all_mids)}
        if all_mids
        else {}
    )
    candidates = []
    for doc in all_event_docs:
        live_rows = []
        if doc.source_message_ids:
            for mid in doc.source_message_ids:
                row = live_by_mid.get(mid)
                if row is None:
                    continue
                try:
                    if instant(row.timestamp) >= before:
                        continue
                except (TypeError, ValueError):
                    continue
                live_rows.append(row)
            if not live_rows:
                continue
        covered_mids.update(row.message_id for row in live_rows)
        if existing_event_ids.intersection(doc.event_ids):
            continue
        timestamps = _doc_timestamps(doc, live_rows)
        day_meta_ok = (doc.active_date_from <= day <= (doc.active_date_to or doc.active_date_from)) if by_dialogue else (
            doc.date_from <= day <= (doc.date_to or doc.date_from)
        )
        if not _matches_period(timestamps, day, period_hours, by_dialogue, zone, allow_day_metadata=day_meta_ok):
            continue
        summary_text = "\n".join(s for s in doc.summaries if s).strip() or doc.display_text.strip()
        if not summary_text:
            continue
        candidates.append((doc, summary_text))

    if not candidates or limit < 1:
        return [], covered_mids

    texts = [text for _, text in candidates]
    score_fn = getattr(getattr(service, "semantic_index", None), "score", None)
    sem_scores = (
        [float(s) for s in score_fn(comparison, texts)]
        if callable(score_fn)
        else [0.0] * len(candidates)
    )
    terms = _word_query_terms(comparison) or tuple(sorted(content_terms(comparison)))
    scored = []
    for idx, (doc, summary_text) in enumerate(candidates):
        fields = doc.search_fields or (summary_text,)
        norm = _normalized(" ".join(fields))
        _, lex = _word_overlap(comparison, fields, norm, terms)
        speaker_bonus = 0.0
        if speaker == "user" and "human" in doc.subject_ids:
            speaker_bonus = 0.08
        elif speaker == "assistant" and "k" in doc.subject_ids:
            speaker_bonus = 0.08
        combined = sem_scores[idx] + 0.35 * lex + speaker_bonus
        scored.append((combined, sem_scores[idx], lex, idx, doc, summary_text))

    scored.sort(key=lambda item: (-item[0], -item[2], item[3]))
    cap = min(3, limit)
    top_score = scored[0][0]
    if len(scored) <= cap:
        chosen = scored
    else:
        chosen = [item for item in scored[:cap] if item[0] >= top_score - 0.12]
        if not chosen:
            chosen = scored[:1]

    materials = [
        Material(
            "event",
            f"event:{doc.event_ids[0]}" if doc.event_ids else doc.document_id,
            f"{day} · {summary_text}",
            doc.source_message_ids,
            doc.event_ids,
        )
        for _combined, _sem, _lex, _idx, doc, summary_text in chosen
    ]
    return materials, covered_mids


def _raw_day_candidates(
    service,
    *,
    day: str,
    before: datetime,
    anchor,
    period_hours: tuple[int, ...],
    by_dialogue: bool,
    skip_mids: set[str],
    covered_mids: set[str],
    require_unboxed_strong: bool,
    comparison: str,
    speaker: str,
    limit: int,
    zone: ZoneInfo,
) -> list[Material]:
    chat = getattr(getattr(service, "source", None), "chat", None)
    if chat is None or limit < 1:
        return []
    query_sql = (
        f"SELECT {chat._fields} FROM conversation_messages "
        "WHERE (calendar_date=? OR active_date=?) AND role IN ('user', 'assistant') "
        f"AND {chat._nonempty_condition} ORDER BY timestamp, id"
    )
    with chat._connect() as db:
        rows = db.execute(query_sql, (day, day)).fetchall()
    messages = chat._accepted_rows(rows)
    terms = _word_query_terms(comparison) or tuple(sorted(content_terms(comparison)))
    filtered = []
    for row in messages:
        if row.source_kind != "chat":
            continue
        if row.message_id in skip_mids:
            continue
        if require_unboxed_strong and row.message_id in covered_mids:
            continue
        stamp = _local_stamp(row.timestamp, zone)
        if stamp is None:
            continue
        try:
            if instant(row.timestamp) >= before:
                continue
        except (TypeError, ValueError):
            continue
        if by_dialogue:
            if row.active_date != day:
                continue
            if period_hours and not matches_active_period(row.timestamp, day, period_hours):
                continue
        else:
            if stamp.date().isoformat() != day:
                continue
            if period_hours and stamp.hour not in period_hours:
                continue
        clean = sanitize_archive_text(row.content, limit=400).strip()
        if len(clean) < 2:
            continue
        norm = _normalized(clean)
        _, lex = _word_overlap(comparison, (clean,), norm, terms)
        filtered.append((lex, row, stamp, clean))

    if not filtered:
        return []
    if len(filtered) > 40:
        filtered.sort(key=lambda item: (-item[0], item[2], item[1].row_id))
        filtered = filtered[:40]

    scorer = getattr(service, "semantic_index", None)
    compare = (getattr(scorer, "score_dialogue", None) or getattr(scorer, "score", None)) if scorer is not None else None
    texts = [item[3] for item in filtered]
    sem_scores = [float(s) for s in compare(comparison, texts)] if callable(compare) else [0.0] * len(filtered)

    scored = []
    for idx, (lex, row, stamp, clean) in enumerate(filtered):
        sem = sem_scores[idx]
        if require_unboxed_strong and lex < 0.20 and sem < 0.50:
            continue
        speaker_bonus = 0.06 if (speaker and row.role == speaker) else 0.0
        combined = sem + 0.40 * lex + speaker_bonus
        scored.append((combined, sem, lex, idx, row, stamp, clean))

    if not scored:
        return []
    scored.sort(key=lambda item: (-item[0], -item[2], item[5], item[3]))
    cap = min(3, limit)
    top_score = scored[0][0]
    if top_score >= 0.35:
        chosen = [item for item in scored[:cap] if item[0] >= top_score - 0.15] or scored[:1]
    elif len(scored) <= cap:
        chosen = scored
    else:
        chosen = [item for item in scored[:cap] if item[0] >= top_score - 0.10] or scored[:1]

    materials = []
    for _combined, _sem, _lex, _idx, row, stamp, clean in chosen:
        who = "人类伙伴" if row.role == "user" else "AI"
        materials.append(
            Material(
                "original",
                row.message_id,
                f"{day} {stamp:%H:%M} {who}（#{row.message_id}）：{clean}",
                (row.message_id,),
                (),
            )
        )
    return materials


def read_dated_day_fallback(
    service,
    query,
    *,
    day: str,
    before: datetime,
    reference_date,
    anchor,
    period_hours: tuple[int, ...] = (),
    by_dialogue: bool = False,
    existing_event_ids: tuple[str, ...] = (),
    existing_message_ids: tuple[str, ...] = (),
    limit: int = 3,
) -> list[Material]:
    """Return bounded, source-verified day events or unboxed raw turns for an explicit past day."""
    today = anchor.active_date if (anchor and anchor.active_date) else reference_date.isoformat()
    if not day or day >= today or day in query.exclude_active_dates or limit < 1:
        return []

    zone = ZoneInfo(TIMEZONE)
    comparison = query.comparison_text or dated_comparison(query.text, reference_date)[0]
    speaker = _speaker_hint(query.text)
    excluded = set(query.exclude_message_ids) | set(existing_message_ids)
    event_materials, covered_mids = _event_candidates(
        service,
        query,
        day=day,
        before=before,
        anchor=anchor,
        period_hours=tuple(period_hours),
        by_dialogue=by_dialogue,
        existing_event_ids=set(existing_event_ids),
        comparison=comparison,
        speaker=speaker,
        limit=limit,
        zone=zone,
    )
    if len(event_materials) >= limit:
        return event_materials[:limit]

    raw_materials = _raw_day_candidates(
        service,
        day=day,
        before=before,
        anchor=anchor,
        period_hours=tuple(period_hours),
        by_dialogue=by_dialogue,
        skip_mids=excluded | covered_mids if event_materials else excluded,
        covered_mids=covered_mids,
        require_unboxed_strong=bool(event_materials),
        comparison=comparison,
        speaker=speaker,
        limit=limit - len(event_materials),
        zone=zone,
    )
    return [*event_materials, *raw_materials][:limit]
