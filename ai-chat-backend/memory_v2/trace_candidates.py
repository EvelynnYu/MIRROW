"""Compact rejected candidates in traces while capping persisted full detail rows."""
from __future__ import annotations

import os
from typing import Any, Mapping, Sequence

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_DEFAULT_MAX_ELIMINATED_DETAILS = 3
_FULL_MAX_ELIMINATED_DETAILS = 20

_COMPACT_CANDIDATE_KEYS = (
    "rank",
    "decision",
    "reason",
    "summary_selected",
    "evidence_selected",
    "retrieval_decision",
    "source_layer",
    "document_id",
    "date_from",
    "date_to",
    "score",
    "lexical_score",
    "fuzzy_score",
    "semantic_score",
    "context_score",
    "support_level",
    "support_reason",
    "matched_terms",
    "lexical_support_allowed",
)


def _eliminated_text(row: Mapping[str, Any]) -> str:
    display = str(row.get("display_text") or "")
    if display:
        return display
    summaries = row.get("summaries") or ()
    if isinstance(summaries, (list, tuple)):
        return "\n".join(str(item) for item in summaries if item)
    return ""


def _resolve_detail_limit(max_eliminated_details: int | None) -> int:
    if max_eliminated_details is not None:
        return max(0, int(max_eliminated_details))
    if os.environ.get("MIRROW_MEMORY_V2_TRACE_FULL_DETAILS", "").strip().casefold() in _TRUE_VALUES:
        return _FULL_MAX_ELIMINATED_DETAILS
    raw = os.environ.get("MIRROW_MEMORY_V2_TRACE_MAX_ELIMINATED_DETAILS", "").strip()
    if not raw:
        return _DEFAULT_MAX_ELIMINATED_DETAILS
    try:
        return max(0, int(raw))
    except ValueError:
        return _DEFAULT_MAX_ELIMINATED_DETAILS


def has_eliminated_overflow(row: Mapping[str, Any]) -> bool:
    """Return True iff the candidate carries bulky text/IDs/anchors beyond its compact card."""
    text = _eliminated_text(row)
    if len(text) > 240:
        return True
    source_ids = row.get("source_message_ids") or ()
    if isinstance(source_ids, (list, tuple)) and len(source_ids) > 3:
        return True
    anchors = row.get("source_anchors")
    if isinstance(anchors, (list, tuple)) and len(anchors) > 0:
        return True
    summaries = row.get("summaries")
    if isinstance(summaries, (list, tuple)) and len(summaries) > 0:
        joined = "\n".join(str(item) for item in summaries if item)
        if joined and joined != text[:240]:
            return True
    return False


def compact_eliminated_candidate(
    row: Mapping[str, Any],
    *,
    rank: int,
    detail_available: bool,
) -> dict[str, Any]:
    """Build the bounded compact metadata representation of an eliminated candidate."""
    text = _eliminated_text(row)
    source_ids = list(row.get("source_message_ids") or ())
    compact = {key: row[key] for key in _COMPACT_CANDIDATE_KEYS if key in row}
    compact.update(
        rank=rank,
        display_text=text[:240],
        display_text_truncated=len(text) > 240 or bool(row.get("display_text_truncated")),
        source_message_ids=source_ids[:3],
        omitted_source_message_id_count=(
            max(0, len(source_ids) - 3)
            + int(row.get("omitted_source_message_id_count") or 0)
        ),
    )
    if detail_available:
        compact["detail_available"] = True
    else:
        compact.pop("detail_available", None)
    return compact


def split_candidate_details(
    candidates: Sequence[Mapping[str, Any]],
    *,
    max_chars: int,
    max_eliminated_details: int | None = None,
):
    del max_chars
    detail_limit = _resolve_detail_limit(max_eliminated_details)
    rows = [dict(row) for row in candidates]
    details: list[tuple[int, dict[str, Any]]] = []
    for index, row in enumerate(rows):
        if row.get("decision") != "eliminated":
            continue
        rank = int(row.get("rank", index + 1))
        store_detail = len(details) < detail_limit and has_eliminated_overflow(row)
        if store_detail:
            details.append((rank, row))
        rows[index] = compact_eliminated_candidate(row, rank=rank, detail_available=store_detail)
    return rows, details

