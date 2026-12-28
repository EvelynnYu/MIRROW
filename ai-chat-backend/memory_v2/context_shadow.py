"""Read-only Context Builder bridge for Memory V2 recall.

The legacy entrypoint remains a content-free shadow observer.  The explicit
``enabled`` mode may return the same bounded projection to Context Builder;
neither mode writes memory authority data.
"""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass, field, replace
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from time import perf_counter
from typing import Any, Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

from time_utils import TIMEZONE
from .active_query_plan import ActiveQueryPlan
from .cognition_recall import CognitionRecallIndex
from .conversation_source import ConversationSource
from .legacy_recall import LegacyArchiveRecallIndex
from .material_routing import CLOCK, ROUTING_VERSION, dated_comparison, matches_active_period
from .multi_source_recall import ConversationWindowRecallIndex, MultiSourceRecallIndex
from .period_recall import PeriodRecallIndex
from .recall import EventRecallIndex, RecallQuery, _normalized
from .recall_candidates import SQLiteFTSCandidateSelector
from .recall_context import (
    RecallContextPolicy,
    RecallContextProjection,
    _human_date,
    build_recall_context,
    select_summary_hits,
)
from .recall_evidence import RecallEvidenceBundle
from .recall_query import build_recall_query_envelope
from .recall_routing import route_recall_query
from .recall_session import get_recall_session_cache
from .recall_service import ShadowRecallExecution, run_shadow_recall
from .semantic_candidates import (
    HybridRecallCandidateSelector,
    SQLiteSemanticCandidateIndex,
)
from .source_time import instant


_TRUE_VALUES = {"1", "true", "yes", "on"}
_NON_CONTENT_PLACEHOLDER_QUERIES = frozenset({
    "🔈 语音消息",
    "语音消息",
    "[语音消息]",
    "[图片消息]",
    "[包含图片的消息]",
})


def _is_empty_or_placeholder_query(query_text: str) -> bool:
    cleaned = str(query_text or "").strip()
    return not cleaned or cleaned in _NON_CONTENT_PLACEHOLDER_QUERIES


@dataclass(frozen=True)
class ContextShadowObservation:
    status: str
    duration_ms: float = 0.0
    candidate_count: int = 0
    evaluated_count: int = 0
    returned_count: int = 0
    semantic_available: bool = False
    semantic_status: str = "disabled"
    evidence_expanded: bool = False
    rendered_hit_count: int = 0
    rendered_chars: int = 0
    truncated: bool = False
    error_type: str = ""
    trace_id: str = ""
    event_rerank: dict | None = None

    def safe_observation(self) -> dict[str, object]:
        return {
            "status": self.status,
            "injected": False,
            "duration_ms": round(self.duration_ms, 1),
            "candidate_count": self.candidate_count,
            "evaluated_count": self.evaluated_count,
            "returned_count": self.returned_count,
            "semantic_available": self.semantic_available,
            "semantic_status": self.semantic_status,
            "evidence_expanded": self.evidence_expanded,
            "rendered_hit_count": self.rendered_hit_count,
            "rendered_chars": self.rendered_chars,
            "truncated": self.truncated,
            "error_type": self.error_type,
            "trace_id": self.trace_id,
            **({"event_rerank": self.event_rerank} if self.event_rerank else {}),
        }


class MemoryV2ContextShadow:
    """Long-lived read-only recall graph plus a rebuildable candidate cache."""

    def __init__(
        self,
        memory_db_paths: Sequence[str | Path],
        authority_db_path: str | Path,
        cache_path: str | Path,
        *,
        cognition_entry_loader: Callable[[], Sequence[Mapping[str, Any]]] | None = None,
        semantic_index: SQLiteSemanticCandidateIndex | None = None,
        semantic_setup_status: str = "disabled",
        canonical_sessions_only: bool = False,
    ):
        if not memory_db_paths:
            raise ValueError("Memory V2 shadow needs at least one memory database")
        resolved_memory_paths = tuple(Path(path).resolve() for path in memory_db_paths)
        self.memory_paths = resolved_memory_paths
        authority_path = Path(authority_db_path).resolve()
        if any(not path.is_file() for path in resolved_memory_paths):
            raise FileNotFoundError("a configured Memory V2 shadow database is missing")
        if not authority_path.is_file():
            raise FileNotFoundError("the conversation authority database is missing")

        self.source = ConversationSource(
            authority_path,
            canonical_sessions_only=canonical_sessions_only,
        )
        self.lexical_selector = SQLiteFTSCandidateSelector(cache_path)
        self.semantic_index = semantic_index
        self.semantic_setup_status = semantic_setup_status
        self.selector = (
            HybridRecallCandidateSelector(
                self.lexical_selector,
                semantic_index,
            )
            if semantic_index is not None
            else self.lexical_selector
        )
        from .autobiographical import load_recollections_by_message_id

        try:
            recollections_by_message_id = load_recollections_by_message_id(authority_path)
        except Exception:
            # This projection is optional and additive.  A legacy diary schema
            # or one malformed row must never take production recall offline.
            recollections_by_message_id = {}
        indexes: list[EventRecallIndex] = []
        from .source_reviews import EventSourceReviews
        for memory_path in resolved_memory_paths:
            indexes.append(EventRecallIndex(
                memory_path,
                recollections_by_message_id=recollections_by_message_id,
                source_reviews=EventSourceReviews(authority_path),
            ))
            indexes.append(PeriodRecallIndex(
                memory_path,
                period_kinds=("week", "month", "quarter", "year"),
            ))
        indexes.append(ConversationWindowRecallIndex(self.source))
        indexes.append(LegacyArchiveRecallIndex(authority_path))
        if cognition_entry_loader is None:
            indexes.append(CognitionRecallIndex(authority_path))
        else:
            indexes.append(
                CognitionRecallIndex(
                    authority_path,
                    entry_loader=cognition_entry_loader,
                )
            )
        self.index = MultiSourceRecallIndex(
            indexes,
            semantic_scorer=semantic_index,
            candidate_selector=self.selector,
        )

    def close(self) -> None:
        self.lexical_selector.close()
        if self.semantic_index is not None:
            self.semantic_index.close()

    def collect_reachable_semantic_cache_texts(self) -> tuple[str, ...]:
        """Collect current source-backed texts whose derived vectors belong in semantic_text_cache."""
        from .episode_node_reading import load_episode_node_read_model

        documents = self.index.load_documents()
        texts: list[str] = []
        seen: set[str] = set()

        def add(value: str) -> None:
            if value and value not in seen:
                seen.add(value)
                texts.append(value)

        for doc in documents:
            if doc.semantic_text:
                add(doc.semantic_text)
            if doc.topics or doc.keywords:
                add("\n".join((*doc.topics, *doc.keywords)))

        node_model = load_episode_node_read_model(self)
        for body in node_model.prewarmed_bodies.values():
            add(body)
        return tuple(texts)

    def prune_semantic_text_cache(self, *, vacuum_incremental: bool = True) -> dict[str, int]:
        """Prune unreachable derived vectors from semantic_text_cache without deleting sources."""
        if self.semantic_index is None:
            return {"before_count": 0, "deleted_count": 0, "after_count": 0}
        reachable = self.collect_reachable_semantic_cache_texts()
        return self.semantic_index.prune_unreachable_text_cache(
            reachable,
            vacuum_incremental=vacuum_incremental,
        )

    def prewarm(self) -> ContextShadowObservation:
        """Materialize read models and optional vectors outside the chat path."""

        started = perf_counter()
        try:
            documents = self.index.load_documents()
            semantic_status = self.semantic_setup_status
            if isinstance(self.selector, HybridRecallCandidateSelector):
                semantic_status = self.selector.semantic_status
                if semantic_status == "ok" and self.semantic_index is not None:
                    self.semantic_index.score("记忆检索预热", ())
                    if self.semantic_index.allow_rebuild:
                        extra_texts = [
                            doc.semantic_text
                            for doc in documents
                            if doc.source_layer == "legacy" and doc.semantic_text
                        ]
                        if extra_texts:
                            try:
                                self.semantic_index.prewarm_texts(extra_texts, persist=True)
                            except Exception:
                                pass
                    from .episode_node_reading import (
                        episode_node_recall_enabled,
                        load_episode_node_read_model,
                    )

                    if episode_node_recall_enabled():
                        try:
                            load_episode_node_read_model(self)
                        except Exception:
                            pass
            return ContextShadowObservation(
                status="ready",
                duration_ms=(perf_counter() - started) * 1000,
                candidate_count=len(documents),
                semantic_available=semantic_status == "ok",
                semantic_status=semantic_status,
            )
        except Exception as exc:
            return ContextShadowObservation(
                status="error",
                duration_ms=(perf_counter() - started) * 1000,
                semantic_status=self.semantic_setup_status,
                error_type=type(exc).__name__,
            )

    def observe(
        self,
        query_text: str,
        *,
        reference_date: date,
        current_message_id: str = "",
        excluded_message_ids: Sequence[str] = (),
    ) -> ContextShadowObservation:
        observation, _, _ = self.observe_with_trace(
            query_text,
            reference_date=reference_date,
            current_message_id=current_message_id,
            excluded_message_ids=excluded_message_ids,
        )
        return observation

    def observe_with_trace(
        self,
        query_text: str,
        *,
        reference_date: date,
        current_message_id: str = "",
        excluded_message_ids: Sequence[str] = (),
        context_policy: RecallContextPolicy | None = None,
        relax_required_hours: bool = False,
        update_session_cache: bool = True,
    ) -> tuple[
        ContextShadowObservation,
        ShadowRecallExecution | None,
        RecallContextProjection | None,
    ]:
        if not str(query_text or "").strip():
            return ContextShadowObservation(status="no_query"), None, None
        started = perf_counter()
        try:
            execution, projection = self.search_with_projection(
                query_text,
                reference_date=reference_date,
                current_message_id=current_message_id,
                excluded_message_ids=excluded_message_ids,
                context_policy=context_policy,
                relax_required_hours=relax_required_hours,
                update_session_cache=update_session_cache,
            )
            return (
                ContextShadowObservation(
                    status="observed",
                    duration_ms=(perf_counter() - started) * 1000,
                    candidate_count=execution.result.candidate_count,
                    evaluated_count=execution.result.evaluated_count or 0,
                    returned_count=len(execution.result.hits),
                    semantic_available=execution.result.semantic_available,
                    semantic_status=execution.result.semantic_status,
                    evidence_expanded=execution.evidence.expanded,
                    rendered_hit_count=projection.rendered_hit_count,
                    rendered_chars=len(projection.text),
                    truncated=projection.truncated,
                ),
                execution,
                projection,
            )
        except Exception as exc:
            return (
                ContextShadowObservation(
                    status="error",
                    duration_ms=(perf_counter() - started) * 1000,
                    semantic_status=self.semantic_setup_status,
                    error_type=type(exc).__name__,
                ),
                None,
                None,
            )

    def search_with_projection(
        self,
        query_text: str,
        *,
        reference_date: date,
        current_message_id: str = "",
        excluded_message_ids: Sequence[str] = (),
        limit: int = 20,
        force_source_detail: bool | None = None,
        context_policy: RecallContextPolicy | None = None,
        automatic: bool = True,
        relax_required_hours: bool = False,
        update_session_cache: bool = True,
    ) -> tuple[ShadowRecallExecution, RecallContextProjection]:
        """Search the shared summary index for automatic or active recall."""

        from datetime import datetime, time
        from .source_time import instant

        if not 1 <= int(limit) <= 20:
            raise ValueError("Memory V2 search limit must be within 1..20")
        anchor = next(iter(self.source.read_message_ids((current_message_id,))), None) if current_message_id else None
        current_active_dates = (anchor.active_date,) if anchor and anchor.active_date else ()
        private_dialogue = automatic and bool(context_policy and context_policy.private_dialogue)
        if anchor:
            if anchor.active_date:
                try:
                    reference_date = date.fromisoformat(anchor.active_date)
                except ValueError:
                    reference_date = instant(anchor.timestamp).astimezone(ZoneInfo('Asia/Shanghai')).date()
            else:
                reference_date = instant(anchor.timestamp).astimezone(ZoneInfo('Asia/Shanghai')).date()
        recent_messages = (
            self.source.read_recent_dialogue_before(current_message_id, include_delivered=private_dialogue)
            if current_message_id
            else ()
        )
        query_envelope = build_recall_query_envelope(
            query_text,
            recent_messages,
            reference_date=reference_date,
        )
        before = (
            instant(anchor.timestamp)
            if anchor
            else datetime.combine(reference_date, time.max, ZoneInfo(TIMEZONE))
        )
        today = anchor.active_date if anchor else reference_date.isoformat()
        anchor_local_day = ""
        if anchor and anchor.timestamp:
            try:
                anchor_local_day = instant(anchor.timestamp).astimezone(ZoneInfo(TIMEZONE)).date().isoformat()
            except (TypeError, ValueError):
                anchor_local_day = ""
        cutoff_day = max(
            d for d in (
                reference_date.isoformat(),
                anchor.active_date if anchor else "",
                anchor.calendar_date if anchor else "",
                anchor_local_day,
            ) if d
        )
        cutoff_ts = anchor.timestamp if (anchor and anchor.timestamp) else ""
        if automatic and getattr(query_envelope, "topic_reset_query", ""):
            query_for_recall = query_envelope.topic_reset_query
            query_variants = ()
            query_context_text = ""
            query_support_text = ""
        elif automatic and query_envelope.is_turn_correction and query_envelope.effective_query:
            query_for_recall = query_envelope.effective_query
            query_variants = (query_text,) if query_for_recall != query_text else ()
            query_context_text = query_envelope.context_text
            query_support_text = query_envelope.support_text
        elif automatic and getattr(query_envelope, "referent_anchored_query", ""):
            query_for_recall = query_envelope.referent_anchored_query
            query_variants = (query_text,) if query_for_recall != query_text else ()
            query_context_text = query_envelope.context_text
            query_support_text = query_envelope.support_text
        elif automatic and query_envelope.referent_resolved_query:
            query_for_recall = query_envelope.referent_resolved_query
            query_variants = (query_text,) if query_for_recall != query_text else ()
            query_context_text = query_envelope.context_text
            query_support_text = query_envelope.support_text
        else:
            query_for_recall = query_text
            query_variants = ()
            query_context_text = query_envelope.context_text
            query_support_text = query_envelope.support_text if automatic else None
        query = RecallQuery(
            text=query_for_recall,
            variants=query_variants,
            context_text=query_context_text,
            support_text=query_support_text,
            automatic=automatic,
            private_dialogue=private_dialogue,
            reply_reference=bool(private_dialogue and query_envelope.reply_to_question),
            exclude_message_ids=tuple(dict.fromkeys(str(mid) for mid in
                (*excluded_message_ids, current_message_id) if mid)),
            exclude_active_dates=current_active_dates,
            max_date=cutoff_day,
            max_timestamp=cutoff_ts,
        )
        if automatic:
            from .material_recall import automatic_projection
            execution, projection = automatic_projection(self, query, query_envelope, reference_date,
                anchor, int(limit), context_policy, force_source_detail, recent_messages,
                relax_required_hours=relax_required_hours)
        else:
            import logging
            import sqlite3

            execution = run_shadow_recall(self.index, self.source, query, reference_date=reference_date,
                limit=int(limit), force_source_detail=force_source_detail, query_envelope=query_envelope)
            projection = build_recall_context(execution.result, execution.evidence, policy=context_policy)
            if self.semantic_index is not None:
                from .episode_node_reading import apply_episode_node_overlay
                from .material_recall import _merge

                full_policy = context_policy or RecallContextPolicy()
                excluded = set(query.exclude_message_ids)
                try:
                    projection, node_materials, _ = apply_episode_node_overlay(
                        self,
                        query,
                        execution,
                        projection,
                        anchor=anchor,
                        reference_date=reference_date,
                        full_policy=full_policy,
                        episode_policy=full_policy,
                        lanes=(),
                        materials=[],
                        before=before,
                        today=today,
                        excluded=excluded,
                        limit=int(limit),
                        automatic=False,
                    )
                    if node_materials:
                        projection = _merge(projection, node_materials)
                except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
                    logging.getLogger(__name__).info("Episode node deep recall unavailable (%s)", type(exc).__name__)
            try:
                from .material_recall import _merge, quote_fragment_materials
                frag_items = quote_fragment_materials(
                    self,
                    query_text,
                    anchor,
                    set(query.exclude_message_ids),
                    int(limit),
                    before=before,
                    date_from=execution.routing.date_from if execution.routing and execution.routing.time_precision != "fuzzy" else "",
                    date_to=execution.routing.date_to if execution.routing and execution.routing.time_precision != "fuzzy" else "",
                    existing_mids=projection.rendered_anchor_message_ids,
                    recent=recent_messages,
                )
                if frag_items:
                    projection = _merge(projection, frag_items)
            except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
                logging.getLogger(__name__).info("Quote fragment deep recall unavailable (%s)", type(exc).__name__)
        if current_message_id and update_session_cache:
            get_recall_session_cache().store(
                (current_message_id,),
                query_text=query_text,
                execution=execution,
                limit=int(limit),
                source_detail_requested=(
                    bool(force_source_detail)
                    if force_source_detail is not None
                    else execution.routing.needs_source_detail
                ),
                origin="automatic",
            )
        return execution, projection


def _trace_candidate(
    execution: ShadowRecallExecution,
    projection: RecallContextProjection | None = None,
) -> list[dict[str, object]]:
    def bounded(values: Sequence[Any], limit: int) -> tuple[list[Any], int]:
        items = list(values)
        return items[:limit], max(0, len(items) - limit)

    def bounded_text(value: str, limit: int = 12_000) -> tuple[str, bool]:
        text = str(value or "")
        return text[:limit], len(text) > limit

    summary_identities = (
        set(projection.rendered_documents)
        if projection is not None
        else {
            (hit.document.source_layer, hit.document.document_id)
            for _rank, hit in select_summary_hits(
                execution.result.hits,
                max_hits=RecallContextPolicy().max_hits,
            )
        }
    )
    evidence_identities = {
        (
            execution.result.hits[group.rank - 1].document.source_layer,
            execution.result.hits[group.rank - 1].document.document_id,
        )
        for group in execution.evidence.groups
        if 0 < group.rank <= len(execution.result.hits)
    }
    evidence_message_ids = {
        message.message_id
        for group in execution.evidence.groups
        for message in group.messages
    }
    decisions = (
        tuple(
            (decision.hit, decision.decision, decision.reason)
            for decision in execution.result.decisions
        )
        or tuple(
            (hit, "selected", "selected_top_k")
            for hit in execution.result.hits
        )
    )
    rows: list[dict[str, object]] = []
    from .process_reading import representative_points
    from .recall_admission import recall_support_reason
    for rank, (hit, raw_decision, reason) in enumerate(decisions, start=1):
        document = hit.document
        identity = (document.source_layer, document.document_id)
        summary_selected = identity in summary_identities
        evidence_selected = identity in evidence_identities
        selected = summary_selected or evidence_selected
        if summary_selected and evidence_selected:
            projection_reason = "selected_summary_and_evidence"
        elif summary_selected:
            projection_reason = "selected_summary"
        elif evidence_selected:
            projection_reason = "selected_evidence"
        elif set(document.source_message_ids).intersection(evidence_message_ids):
            projection_reason = "overlapping_source_evidence"
        elif raw_decision == "selected":
            projection_reason = "projection_limit"
        else:
            projection_reason = str(reason or "output_limit")
        event_ids, omitted_event_ids = bounded(document.event_ids, 80)
        source_message_ids, omitted_source_message_ids = bounded(
            document.source_message_ids, 120
        )
        source_anchors, omitted_source_anchors = bounded(document.source_anchors, 40)
        summaries, omitted_summaries = bounded(document.summaries, 24)
        display_text, display_text_truncated = bounded_text(document.display_text)
        rows.append(
            {
                "rank": rank,
                "decision": "selected" if selected else "eliminated",
                "reason": projection_reason,
                "summary_selected": summary_selected,
                "evidence_selected": evidence_selected,
                "retrieval_decision": str(raw_decision),
                "source_layer": document.source_layer,
                "document_id": document.document_id,
                "event_ids": event_ids,
                "omitted_event_id_count": omitted_event_ids,
                "source_message_ids": source_message_ids,
                "omitted_source_message_id_count": omitted_source_message_ids,
                "source_anchors": [
                    {
                        "message_id": anchor.message_id,
                        "span_start": anchor.span_start,
                        "span_end": anchor.span_end,
                        "span_digest": anchor.span_digest,
                    }
                    for anchor in source_anchors
                ],
                "omitted_source_anchor_count": omitted_source_anchors,
                "summaries": summaries,
                "omitted_summary_count": omitted_summaries,
                "display_text": display_text,
                "display_text_truncated": display_text_truncated,
                "subject_ids": list(document.subject_ids),
                "participant_ids": list(document.participant_ids),
                "knower_ids": list(document.knower_ids),
                "event_types": list(document.event_types),
                "facets": list(document.facets),
                "source_kinds": list(document.source_kinds),
                "active_date_from": document.active_date_from,
                "active_date_to": document.active_date_to,
                "date_from": document.date_from,
                "date_to": document.date_to,
                "importance": document.importance,
                "confidence": document.confidence,
                "score": round(hit.score, 6),
                "lexical_score": round(hit.lexical_score, 6),
                "fuzzy_score": round(hit.fuzzy_score, 6),
                "semantic_score": (
                    round(hit.semantic_score, 6)
                    if hit.semantic_score is not None
                    else None
                ),
                "rarity_score": round(hit.rarity_score, 6),
                "context_score": hit.context_score,
                "support_level": recall_support_reason(hit)[0],
                "support_reason": recall_support_reason(hit)[1],
                "lexical_support_allowed": hit.lexical_support_allowed,
                "recurrence": {
                    "label": document.recurrence_label,
                    "retrieved_document_count": len(document.recurrence_members),
                    "member_document_ids": list(document.recurrence_members),
                    "count_kind": "retrieved_documents_not_occurrences",
                } if document.recurrence_members else None,
                "direct_match": hit.direct_match,
                "matched_terms": list(hit.matched_terms),
                "matched_keywords": list(hit.matched_keywords),
                "keyword_score": hit.keyword_score,
                "topic_score": hit.topic_score,
                "matched_event_ids": list(document.matched_event_ids),
                "topics": list(document.topics),
                "reading_points": [
                    {
                        "event_id": point.node.event_id,
                        "document_id": point.document.document_id,
                        "relation": point.relation,
                        "label": point.label,
                        "occurred_at": point.node.occurred_at,
                        "reported_at": point.node.reported_at,
                        "temporal_basis": point.node.temporal_basis,
                        "summary": bounded_text(point.node.summary, 1_200)[0],
                        "source_message_ids": list(point.node.source_message_ids[:12]),
                        "summary_rendered": bool(projection is not None and
                                                 point.node.event_id in projection.rendered_event_ids),
                    }
                    for point in representative_points(hit)
                ],
            }
        )
    if projection and projection.routed_materials:
        indexed = {(row['source_layer'], row['document_id']) for row in rows}
        text_by_identity = {
            (layer, key): text
            for layer, key, text in getattr(projection, "routed_material_texts", ())
        }
        for layer, key, mids, eids in projection.routed_materials:
            if (layer, key) in indexed:
                continue
            raw_text = str(text_by_identity.get((layer, key), "") or "").strip()
            display_text, display_text_truncated = (
                bounded_text(raw_text, 1_200) if raw_text else ("", False)
            )
            day_match = (
                re.search(r"(?:^|\b|_)(20\d{2}-\d{2}-\d{2})(?:\b|_|$)", display_text[:48])
                or re.search(r"(?:^|\b|_)(20\d{2}-\d{2}-\d{2})(?:\b|_|$)", str(key))
            )
            row: dict[str, object] = {
                "rank": len(rows) + 1,
                "source_layer": layer,
                "document_id": key,
                "source_message_ids": list(mids),
                "event_ids": list(eids),
                "decision": "selected",
                "reason": "selected_material",
                "summary_selected": layer != "original",
                "evidence_selected": layer == "original",
                "retrieval_decision": "selected",
            }
            if display_text:
                row["display_text"] = display_text
                row["display_text_truncated"] = display_text_truncated
            if day_match:
                row["date_from"] = day_match.group(1)
                row["date_to"] = day_match.group(1)
            rows.append(row)
    return rows


def _trace_evidence(bundle: RecallEvidenceBundle) -> dict[str, object]:
    return {
        **bundle.safe_observation(),
        "groups": [
            {
                "rank": group.rank,
                "direct_match": group.direct_match,
                "requested_anchor_count": group.requested_anchor_count,
                "missing_anchor_count": group.missing_anchor_count,
                "omitted_anchor_count": group.omitted_anchor_count,
                "messages": [
                    {
                        "message_id": message.message_id,
                        "timestamp": message.timestamp,
                        "role": message.role,
                        "source_kind": message.source_kind,
                        "event_type": message.event_type,
                        "content": message.content,
                        "is_anchor": message.is_anchor,
                        "content_truncated": message.content_truncated,
                        "span_selected": message.span_selected,
                        "span_fallback": message.span_fallback,
                    }
                    for message in group.messages
                ],
            }
            for group in bundle.groups
        ],
    }


def _record_trace(
    query_text: str,
    *,
    reference_date: date,
    current_message_id: str,
    session_id: str,
    observation: ContextShadowObservation,
    execution: ShadowRecallExecution | None = None,
    projection: RecallContextProjection | None = None,
    index_version: str = "",
    mode: str = "shadow",
    memory_echo: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Attach an opaque trace ID without changing recall success/failure."""

    safe = observation.safe_observation()
    try:
        from .trace_store import (
            TRACE_INDEX_VERSION,
            get_default_trace_store,
            trace_enabled,
        )

        if trace_enabled():
            safe["trace_id"] = get_default_trace_store().create_trace(
                query_text=query_text,
                status=observation.status,
                reference_date=reference_date.isoformat(),
                session_id=session_id,
                user_message_id=current_message_id,
                mode=mode,
                index_version=index_version or TRACE_INDEX_VERSION,
                metrics={
                    **observation.safe_observation(),
                    "memory_echo": dict(memory_echo or {}),
                    "candidate_counts_by_layer": (
                        dict(execution.result.candidate_counts_by_layer)
                        if execution is not None
                        else {}
                    ),
                    "evaluated_counts_by_layer": (
                        dict(execution.result.evaluated_counts_by_layer)
                        if execution is not None
                        else {}
                    ),
                },
                routing=(
                    execution.routing_observation() if execution is not None else {}
                ),
                candidates=(
                    _trace_candidate(execution, projection)
                    if execution is not None
                    else ()
                ),
                evidence=(
                    _trace_evidence(execution.evidence)
                    if execution is not None
                    else {"expanded": False, "reason": observation.status}
                ),
                expected_projection_text=(projection.text if projection is not None else ""),
            )
    except Exception as exc:
        safe["trace_error_type"] = type(exc).__name__
    return safe


_SEMANTIC_ENV_KEYS = (
    "MIRROW_MEMORY_V2_SEMANTIC_MODEL",
    "MIRROW_MEMORY_V2_MODEL_CACHE",
    "MIRROW_MEMORY_V2_SEMANTIC_REVISION",
    "MIRROW_MEMORY_V2_SEMANTIC_QUERY_INSTRUCTION",
    "MIRROW_MEMORY_V2_SEMANTIC_CACHE",
)


@dataclass(frozen=True)
class _ContextShadowConfiguration:
    memory_paths: tuple[Path, ...]
    authority_path: Path
    lexical_cache_path: Path
    backend_root: Path
    semantic_enabled: bool
    semantic_allow_rebuild: bool
    semantic_environment: tuple[tuple[str, str], ...]


@dataclass
class _ContextShadowState:
    status: str
    service: MemoryV2ContextShadow | None = None
    previous_service: MemoryV2ContextShadow | None = None
    warmup: ContextShadowObservation | None = None
    error_type: str = ""
    refresh_excluded_message_ids: tuple[str, ...] = ()
    done_event: threading.Event = field(default_factory=threading.Event)


_service_lock = threading.Lock()
_service_states: dict[_ContextShadowConfiguration, _ContextShadowState] = {}
_source_quarantine_message_ids: set[str] = set()


def memory_v2_context_mode() -> str:
    """Resolve the explicit three-state cutover mode with shadow compatibility."""

    explicit = os.environ.get("MIRROW_MEMORY_V2_CONTEXT_MODE", "").strip().casefold()
    if explicit in {"disabled", "shadow", "enabled"}:
        return explicit
    legacy_shadow = (
        os.environ.get("MIRROW_MEMORY_V2_CONTEXT_SHADOW", "")
        .strip()
        .casefold()
        in _TRUE_VALUES
    )
    return "shadow" if legacy_shadow else "disabled"


def _enabled() -> bool:
    return memory_v2_context_mode() != "disabled"


def _configured_paths() -> _ContextShadowConfiguration | None:
    # The neutral key is the production name.  Keep the old shadow-only key as
    # a read-compatible alias so an emergency rollback does not require a data
    # or configuration migration.
    raw_memory_paths = (
        os.environ.get("MIRROW_MEMORY_V2_DBS", "").strip()
        or os.environ.get("MIRROW_MEMORY_V2_SHADOW_DBS", "").strip()
    )
    if not raw_memory_paths:
        return None
    memory_paths = tuple(
        Path(value).resolve()
        for value in raw_memory_paths.split(os.pathsep)
        if value.strip()
    )
    if not memory_paths:
        return None
    backend_root = Path(__file__).resolve().parents[1]
    authority_path = Path(
        os.environ.get(
            "MIRROW_MEMORY_V2_AUTHORITY_DB",
            str(backend_root / "events" / "event_chronicle.db"),
        )
    ).resolve()
    cache_path = Path(
        os.environ.get(
            "MIRROW_MEMORY_V2_RECALL_CACHE",
            str(backend_root / ".tmp" / "memory_v2_context_shadow_fts.db"),
        )
    ).resolve()
    semantic_enabled = (
        (
            os.environ.get("MIRROW_MEMORY_V2_SEMANTIC_ENABLED", "").strip()
            or os.environ.get("MIRROW_MEMORY_V2_SEMANTIC_SHADOW", "").strip()
        )
        .casefold()
        in _TRUE_VALUES
    )
    semantic_allow_rebuild = (
        os.environ.get("MIRROW_MEMORY_V2_SEMANTIC_BACKGROUND_REBUILD", "")
        .strip()
        .casefold()
        in _TRUE_VALUES
    )
    return _ContextShadowConfiguration(
        memory_paths=memory_paths,
        authority_path=authority_path,
        lexical_cache_path=cache_path,
        backend_root=backend_root,
        semantic_enabled=semantic_enabled,
        semantic_allow_rebuild=semantic_allow_rebuild,
        semantic_environment=tuple(
            (key, os.environ.get(key, "")) for key in _SEMANTIC_ENV_KEYS
        ),
    )


def _build_and_prewarm_service(
    configuration: _ContextShadowConfiguration,
) -> tuple[MemoryV2ContextShadow, ContextShadowObservation]:
    semantic_index = None
    semantic_setup_status = "disabled"
    if configuration.semantic_enabled:
        try:
            from .semantic_profile import (
                discover_local_semantic_profile,
                open_local_semantic_index,
            )

            profile = discover_local_semantic_profile(
                configuration.backend_root,
                environ=dict(configuration.semantic_environment),
            )
            semantic_index = open_local_semantic_index(
                profile,
                allow_rebuild=configuration.semantic_allow_rebuild,
            )
            semantic_setup_status = "configured"
        except Exception as exc:
            semantic_setup_status = f"setup_error:{type(exc).__name__}"
    service = MemoryV2ContextShadow(
        configuration.memory_paths,
        configuration.authority_path,
        configuration.lexical_cache_path,
        semantic_index=semantic_index,
        semantic_setup_status=semantic_setup_status,
        canonical_sessions_only=True,
    )
    warmup = service.prewarm()
    if semantic_index is None and semantic_setup_status != "disabled":
        warmup = ContextShadowObservation(
            status=warmup.status,
            duration_ms=warmup.duration_ms,
            candidate_count=warmup.candidate_count,
            semantic_available=False,
            semantic_status=semantic_setup_status,
            error_type=warmup.error_type,
        )
    return service, warmup


def _run_warmup(
    configuration: _ContextShadowConfiguration,
    state: _ContextShadowState,
) -> None:
    service: MemoryV2ContextShadow | None = None
    warmup: ContextShadowObservation | None = None
    error_type = ""
    try:
        try:
            service, warmup = _build_and_prewarm_service(configuration)
            if warmup.status != "ready":
                error_type = warmup.error_type or "WarmupError"
        except Exception as exc:
            error_type = type(exc).__name__

        obsolete = False
        previous: MemoryV2ContextShadow | None = None
        reused_previous = False
        with _service_lock:
            current = _service_states.get(configuration)
            if current is not state:
                obsolete = True
            else:
                previous = state.previous_service
                state.previous_service = None
                state.warmup = warmup
                state.error_type = error_type
                if service is not None and not error_type:
                    state.service = service
                    state.status = "ready"
                    # Results cached against the previous index are no longer current,
                    # including empty results produced during source quarantine.
                    get_recall_session_cache().clear()
                    _source_quarantine_message_ids.difference_update(
                        state.refresh_excluded_message_ids
                    )
                    state.refresh_excluded_message_ids = ()
                elif previous is not None:
                    # The prior materialized service remains safe because every
                    # mutated source is filtered at read time while the durable
                    # event status already excludes it.  A failed cache rebuild
                    # must not expose legacy memory as a continuity fallback.
                    state.service = previous
                    state.status = "ready"
                    reused_previous = True
                else:
                    state.service = None
                    state.status = "error"
        if obsolete:
            if service is not None:
                service.close()
            return
        if previous is not None and not reused_previous and previous is not service:
            previous.close()
        if error_type and service is not None:
            service.close()
    finally:
        state.done_event.set()


def _ensure_warmup(
    configuration: _ContextShadowConfiguration,
    *,
    force: bool = False,
    refresh_excluded_message_ids: Sequence[str] = (),
) -> _ContextShadowState:
    with _service_lock:
        existing = _service_states.get(configuration)
        if existing is not None and not force:
            return existing
        carried_exclusions = (
            existing.refresh_excluded_message_ids if existing is not None else ()
        )
        combined_exclusions = tuple(
            dict.fromkeys(
                str(message_id)
                for message_id in (
                    *carried_exclusions,
                    *refresh_excluded_message_ids,
                )
                if str(message_id)
            )
        )
        _source_quarantine_message_ids.update(combined_exclusions)
        if force or combined_exclusions:
            get_recall_session_cache().clear()
        previous = (
            existing.service
            if existing is not None and existing.status == "ready"
            else existing.previous_service if existing is not None else None
        )
        state = _ContextShadowState(
            status="warming",
            previous_service=previous,
            refresh_excluded_message_ids=combined_exclusions,
        )
        _service_states[configuration] = state
        thread = threading.Thread(
            target=_run_warmup,
            args=(configuration, state),
            name="memory-v2-shadow-warmup",
            daemon=True,
        )
        thread.start()
        return state


def _state_observation(state: _ContextShadowState) -> dict[str, object]:
    if state.status == "warming":
        return ContextShadowObservation(status="warming").safe_observation()
    if state.status == "error":
        return ContextShadowObservation(
            status="error",
            error_type=state.error_type or "WarmupError",
        ).safe_observation()
    warmup = state.warmup or ContextShadowObservation(status="ready")
    return warmup.safe_observation()


class RecallIndexWarming(RuntimeError):
    """The requested read model is still being built."""


@contextmanager
def recall_service_snapshot(*, require_ready=False):
    """Borrow a ready read model while preventing concurrent service disposal."""
    configured = _configured_paths()
    if configured is None or not _enabled():
        raise RuntimeError("Memory V2 is not configured or enabled")
    state = _ensure_warmup(configured)
    with _service_lock:
        if _service_states.get(configured) is not state:
            raise RecallIndexWarming("Memory V2 is warming")
        if state.status == "warming" and (require_ready or state.previous_service is None):
            raise RecallIndexWarming("Memory V2 is warming")
        service = (state.service if state.status == "ready"
                   else state.previous_service if state.status == "warming" else None)
        if service is None:
            raise RuntimeError(f"Memory V2 is {state.status}")
        yield service, tuple(_source_quarantine_message_ids)


def wait_for_recall_warmup(timeout: float = 0.5) -> bool:
    """Wait briefly for an in-flight recall index warmup to finish."""
    configured = _configured_paths()
    if configured is None or not _enabled():
        return False
    with _service_lock:
        state = _service_states.get(configured)
        event = state.done_event if state is not None and state.status == "warming" else None
    if event is None:
        return False
    return event.wait(timeout=max(0.0, timeout))


def warm_context_shadow_from_environment(
    *,
    force: bool = False,
) -> dict[str, object]:
    """Start background materialization and return content-free readiness."""

    if not _enabled():
        return ContextShadowObservation(status="disabled").safe_observation()
    configured = _configured_paths()
    if configured is None:
        return ContextShadowObservation(status="not_configured").safe_observation()
    return _state_observation(_ensure_warmup(configured, force=force))


def refresh_context_shadow_from_environment() -> dict[str, object]:
    """Advance the shadow waterline by building a fresh service in background."""

    return warm_context_shadow_from_environment(force=True)


def refresh_context_shadow_for_cognition_commit() -> dict[str, object]:
    """Old cognition is unavailable during rebuilding; events stay readable."""
    with _service_lock:
        for state in _service_states.values():
            for service in (state.service, state.previous_service):
                if service is not None:
                    service.index.exclude_cached_layer('cognition')
        get_recall_session_cache().clear()
    return refresh_context_shadow_from_environment()


def refresh_context_shadow_for_source_commit(
    changed_paths: Sequence[str | Path],
) -> dict[str, object]:
    """Refresh only when an explicitly committed source belongs to this shadow.

    Callers decide which transaction is a visibility boundary.  This function
    deliberately does not watch mtimes or poll the authority database, because
    ordinary active-day message writes must not repeatedly rebuild the shadow.
    """

    if not _enabled():
        return ContextShadowObservation(status="disabled").safe_observation()
    configured = _configured_paths()
    if configured is None:
        return ContextShadowObservation(status="not_configured").safe_observation()
    committed = {Path(path).resolve() for path in changed_paths}
    visible_sources = {*configured.memory_paths, configured.authority_path}
    if committed.isdisjoint(visible_sources):
        return ContextShadowObservation(status="unrelated_source").safe_observation()
    return _state_observation(_ensure_warmup(configured, force=True))


def quarantine_context_shadow_sources(message_ids: Sequence[str]) -> int:
    """Immediately hide mutated source identities from any materialized index.

    This is a process-local safety overlay for the short cache-rebuild window.
    Durable source invalidation belongs to ``event_status_log``; this overlay
    never changes memory authority and is cleared only after a fresh service is
    successfully materialized from the updated databases.
    """

    normalized = {
        str(message_id).strip()
        for message_id in message_ids
        if str(message_id).strip()
    }
    if not normalized or not _enabled():
        return 0
    with _service_lock:
        _source_quarantine_message_ids.update(normalized)
        # This small single-user cache has no reverse source index. Clearing it
        # also covers derived summaries and source-less negative results.
        get_recall_session_cache().clear()
        return len(normalized)


def refresh_context_shadow_for_source_mutation(
    changed_paths: Sequence[str | Path],
    message_ids: Sequence[str],
) -> dict[str, object]:
    """Quarantine mutated sources, then rebuild their configured read models."""

    if not _enabled():
        return ContextShadowObservation(status="disabled").safe_observation()
    configured = _configured_paths()
    if configured is None:
        return ContextShadowObservation(status="not_configured").safe_observation()
    committed = {Path(path).resolve() for path in changed_paths}
    visible_sources = {*configured.memory_paths, configured.authority_path}
    if committed.isdisjoint(visible_sources):
        return ContextShadowObservation(status="unrelated_source").safe_observation()
    normalized = tuple(
        dict.fromkeys(
            str(message_id).strip()
            for message_id in message_ids
            if str(message_id).strip()
        )
    )
    return _state_observation(
        _ensure_warmup(
            configured,
            force=True,
            refresh_excluded_message_ids=normalized,
        )
    )


def observe_context_shadow_from_environment(
    query_text: str,
    *,
    reference_date: date,
    current_message_id: str = "",
    session_id: str = "",
) -> dict[str, object]:
    """Run the observer and optionally persist its bounded local trace."""

    if not _enabled():
        return _record_trace(
            query_text,
            reference_date=reference_date,
            current_message_id=current_message_id,
            session_id=session_id,
            observation=ContextShadowObservation(status="disabled"),
        )
    if _is_empty_or_placeholder_query(query_text):
        return _record_trace(
            query_text, reference_date=reference_date,
            current_message_id=current_message_id, session_id=session_id,
            observation=ContextShadowObservation(status="no_query"),
        )
    configured = _configured_paths()
    if configured is None:
        return _record_trace(
            query_text,
            reference_date=reference_date,
            current_message_id=current_message_id,
            session_id=session_id,
            observation=ContextShadowObservation(status="not_configured"),
        )
    try:
        state = _ensure_warmup(configured)
        with _service_lock:
            current = _service_states.get(configured)
            if current is not state:
                return _record_trace(
                    query_text,
                    reference_date=reference_date,
                    current_message_id=current_message_id,
                    session_id=session_id,
                    observation=ContextShadowObservation(status="warming"),
                )
            service = (
                state.service
                if state.status == "ready"
                else state.previous_service if state.status == "warming" else None
            )
            if service is None:
                status = "warming" if state.status == "warming" else "error"
                return _record_trace(
                    query_text,
                    reference_date=reference_date,
                    current_message_id=current_message_id,
                    session_id=session_id,
                    observation=ContextShadowObservation(
                        status=status,
                        error_type=state.error_type if status == "error" else "",
                    ),
                )
            excluded_message_ids = tuple(_source_quarantine_message_ids)
            observation, execution, projection = service.observe_with_trace(
                query_text,
                reference_date=reference_date,
                current_message_id=current_message_id,
                excluded_message_ids=excluded_message_ids,
            )
        return _record_trace(
            query_text,
            reference_date=reference_date,
            current_message_id=current_message_id,
            session_id=session_id,
            observation=observation,
            execution=execution,
            projection=projection,
            index_version=(
                ROUTING_VERSION
                + (
                    f"+semantic:{service.semantic_index.model_id}"
                    if service.semantic_index is not None
                    else ""
                )
            ),
        )
    except Exception as exc:
        return _record_trace(
            query_text,
            reference_date=reference_date,
            current_message_id=current_message_id,
            session_id=session_id,
            observation=ContextShadowObservation(
                status="error",
                error_type=type(exc).__name__,
            ),
        )


_EVENT_RERANK_CONDITIONAL_LANES = True


def _should_run_event_rerank(
    query_text: str,
    execution: ShadowRecallExecution | None,
    projection: RecallContextProjection | None,
) -> bool:
    if not execution or not projection:
        return False
    rendered_doc_set = set(projection.rendered_documents)
    rendered_hits = tuple(getattr(execution.result, "hits", ()) or ())
    rendered_weak_count = sum(
        1
        for h in rendered_hits
        if getattr(h, "contextual_reason", "") == "weak_evidence_fallback"
        and (h.document.source_layer, h.document.document_id) in rendered_doc_set
    )
    non_weak_rendered_count = max(0, projection.rendered_hit_count - rendered_weak_count)
    non_weak_event_hits = [
        h
        for h in rendered_hits
        if h.document.source_layer == "event"
        and getattr(h, "contextual_reason", "") != "weak_evidence_fallback"
        and ("event", h.document.document_id) in rendered_doc_set
    ]
    non_weak_has_event = bool(non_weak_event_hits) or any(
        item[0] == "event" for item in getattr(projection, "routed_materials", ())
    )
    return bool(
        non_weak_rendered_count >= 2
        or ("episode_node" in projection.rendered_layers)
        or (
            non_weak_rendered_count == 1
            and non_weak_has_event
            and (
                len(_normalized(query_text)) < 4
                or any(
                    getattr(h, "contextual_reason", "") == "rare_stored_keyword"
                    for h in non_weak_event_hits
                )
            )
        )
    )


def _eligible_for_night_window_fallback(
    observation: ContextShadowObservation,
    execution: ShadowRecallExecution | None,
    projection: RecallContextProjection | None,
    rerank_info: Mapping[str, object],
    query_text: str,
    reference_date: date,
) -> bool:
    if observation.status != "observed" or execution is None or projection is None:
        return False
    query = execution.query
    if not query.private_dialogue or not query.automatic:
        return False
    if execution.material_lanes not in (("event",), ("dated_event",)):
        return False
    if (
        not query.date_from
        or query.date_from != query.date_to
        or query.date_basis != "active_date"
        or query.date_from >= reference_date.isoformat()
        or query.date_from in query.exclude_active_dates
    ):
        return False
    req_hours = tuple(query.required_report_hours or ())
    if not req_hours or not (0 in req_hours and 23 in req_hours):
        return False
    if query.located_box_id or query.exact_source_match:
        return False
    from .clock_reading import CLOCK_QUESTION, _CLOCK
    from .material_recall import _substantive_dated_content

    if CLOCK.search(query_text) or _CLOCK.search(query_text) or CLOCK_QUESTION.search(query_text):
        return False
    time_expressions = execution.routing.time_expressions if execution.routing else None
    comparison = (
        query.comparison_text
        or dated_comparison(query_text, reference_date, time_expressions=time_expressions)[0]
    )
    if not _substantive_dated_content(comparison):
        return False
    if projection.rendered_hit_count != 0 or projection.text or projection.routed_materials:
        return False
    if rerank_info:
        return rerank_info.get("status") == "ranked" and rerank_info.get("kept", 0) == 0
    return bool(execution.result and execution.result.semantic_available)


def _annotate_out_of_window_projection(
    execution: ShadowRecallExecution,
    projection: RecallContextProjection,
    *,
    service: MemoryV2ContextShadow | None = None,
    target_date: str,
    original_hours: tuple[int, ...],
) -> tuple[RecallContextProjection, list[str]]:
    if not projection.text or not target_date or not original_hours:
        return projection, []
    zone = ZoneInfo(TIMEZONE)
    out_of_window = False
    times: set[str] = set()

    def _inspect_ts(raw_ts: str) -> None:
        nonlocal out_of_window
        ts = str(raw_ts or "").strip()
        if not ts:
            return
        if matches_active_period(ts, target_date, original_hours):
            return
        out_of_window = True
        if "T" in ts or ":" in ts:
            try:
                local_dt = instant(ts).astimezone(zone)
                times.add(f"{local_dt.hour:02d}:{local_dt.minute:02d}")
            except (TypeError, ValueError):
                pass

    rendered_eids = set(projection.rendered_event_ids)
    rendered_by_id = {
        (doc.source_layer, doc.document_id): doc
        for doc in getattr(projection, "rendered_event_documents", ())
    }
    hits_by_id = {
        (hit.document.source_layer, hit.document.document_id): hit.document
        for hit in execution.result.hits
    }
    for layer, doc_id in projection.rendered_documents:
        if layer != "event":
            continue
        doc = rendered_by_id.get((layer, doc_id)) or hits_by_id.get((layer, doc_id))
        if doc is None:
            continue
        nodes = [
            node for node in doc.event_nodes
            if not rendered_eids or node.event_id in rendered_eids
        ] or list(doc.event_nodes)
        if nodes:
            for node in nodes:
                _inspect_ts(node.reported_at or node.occurred_at)
        elif doc.date_from or doc.active_date_from:
            _inspect_ts(doc.date_from or doc.active_date_from)

    node_box_eids = [
        eid
        for layer, _key, _mids, eids in projection.routed_materials
        if layer == "episode_node"
        for eid in eids
        if eid
    ]
    if node_box_eids and service is not None:
        cached = getattr(service, "_episode_node_read_cache", None)
        model = cached[1] if cached is not None else None
        if model is not None:
            for eid in node_box_eids:
                for nid in model.nodes_by_box.get(eid, ()):
                    node = model.nodes_by_id.get(nid)
                    if node and str(node.get("active_date") or "") == target_date:
                        _inspect_ts(str(node.get("reported_at") or node.get("occurred_at") or ""))

    if not out_of_window:
        return projection, []
    sorted_times = sorted(times)
    if len(sorted_times) > 4:
        times_label = "、".join(sorted_times[:4]) + "等"
    else:
        times_label = "、".join(sorted_times)
    time_note = f"（{times_label}）" if times_label else ""
    header = (
        f"[时段外相近记忆｜昨晚夜间时段未找到匹配，以下为同日（{_human_date(target_date)}）"
        f"其他时段{time_note}的相关记录，真实时间如下，供核对]"
    )
    short_header = f"[昨晚未找到；以下是昨日其他时段记录{time_note}]"
    if len(header) + 2 + len(projection.text) <= projection.hard_char_limit:
        return replace(projection, text=header + "\n\n" + projection.text), sorted_times
    if len(short_header) + 2 + len(projection.text) <= projection.hard_char_limit:
        return replace(projection, text=short_header + "\n\n" + projection.text), sorted_times

    chosen_header = (
        header if projection.hard_char_limit >= len(header) + 2 + 80 else short_header
    )
    if projection.hard_char_limit - len(chosen_header) - 2 < 20:
        chosen_header = short_header
    body_budget = projection.hard_char_limit - len(chosen_header) - 2
    if body_budget <= 0:
        return (
            replace(
                projection,
                text=chosen_header[:max(0, projection.hard_char_limit)],
                truncated=True,
            ),
            sorted_times,
        )

    if body_budget >= 600 and not projection.routed_materials and execution.result.hits:
        rendered_by_doc = {
            (doc.source_layer, doc.document_id): doc
            for doc in getattr(projection, "rendered_event_documents", ())
        }
        hits_by_doc = {
            (hit.document.source_layer, hit.document.document_id): hit
            for hit in execution.result.hits
        }
        kept_hits = []
        for doc_key in projection.rendered_documents:
            hit = hits_by_doc.get(doc_key)
            if hit is None:
                continue
            rendered_doc = rendered_by_doc.get(doc_key)
            kept_hits.append(replace(hit, document=rendered_doc) if rendered_doc is not None else hit)
        if kept_hits:
            default_policy = RecallContextPolicy()
            rebuilt = build_recall_context(
                replace(execution.result, hits=tuple(kept_hits)),
                execution.evidence,
                policy=RecallContextPolicy(
                    max_summary_chars=min(default_policy.max_summary_chars, body_budget),
                    max_total_chars=body_budget,
                    private_dialogue=bool(execution.query.private_dialogue),
                ),
            )
            if rebuilt.rendered_hit_count > 0 and rebuilt.text and len(rebuilt.text) <= body_budget:
                return (
                    replace(
                        rebuilt,
                        text=chosen_header + "\n\n" + rebuilt.text,
                        hard_char_limit=projection.hard_char_limit,
                        truncated=True,
                    ),
                    sorted_times,
                )

    trimmed = (
        (projection.text[:body_budget - 1].rstrip() + "…")
        if body_budget > 1
        else projection.text[:body_budget]
    )
    return replace(projection, text=chosen_header + "\n\n" + trimmed, truncated=True), sorted_times


_OUT_OF_WINDOW_HEADER_RESERVE = 120


def recall_context_from_environment(
    query_text: str,
    *,
    reference_date: date,
    current_message_id: str = "",
    session_id: str = "",
    exclude_message_ids: Sequence[str] = (),
    chat_images: list | None = None,
) -> tuple[dict[str, object], str]:
    """Return prompt text only under the explicit Memory V2 enabled mode.

    The observation is always content-free.  An empty text with status
    ``recalled`` is an authoritative no-hit result.  Ordinary warming/error
    states let Context Builder retain its existing memory section; a source
    mutation instead reads a quarantined prior V2 service or returns an
    authoritative empty result until a fresh service is ready.
    """

    if memory_v2_context_mode() != "enabled":
        return (
            observe_context_shadow_from_environment(
                query_text,
                reference_date=reference_date,
                current_message_id=current_message_id,
                session_id=session_id,
            ),
            "",
        )
    if _is_empty_or_placeholder_query(query_text):
        return (
            _record_trace(
                query_text, reference_date=reference_date,
                current_message_id=current_message_id, session_id=session_id,
                observation=ContextShadowObservation(status="no_query"), mode="enabled",
            ),
            "",
        )
    configured = _configured_paths()
    if configured is None:
        observation = ContextShadowObservation(status="not_configured")
        return (
            _record_trace(
                query_text,
                reference_date=reference_date,
                current_message_id=current_message_id,
                session_id=session_id,
                observation=observation,
                mode="enabled",
            ),
            "",
        )
    try:
        state = _ensure_warmup(configured)
        with _service_lock:
            current = _service_states.get(configured)
            if current is not state:
                observation = ContextShadowObservation(status="warming")
                return (
                    _record_trace(
                        query_text,
                        reference_date=reference_date,
                        current_message_id=current_message_id,
                        session_id=session_id,
                        observation=observation,
                        mode="enabled",
                    ),
                    "",
                )
            service = (
                state.service
                if state.status == "ready"
                else state.previous_service if state.status == "warming" else None
            )
            excluded_message_ids = tuple(dict.fromkeys((
                *_source_quarantine_message_ids,
                *(str(message_id) for message_id in exclude_message_ids if str(message_id)),
            )))
            if service is None:
                status = "warming" if state.status == "warming" else "error"
                observation = ContextShadowObservation(
                    status=status,
                    error_type=state.error_type if status == "error" else "",
                )
                safe = _record_trace(
                    query_text,
                    reference_date=reference_date,
                    current_message_id=current_message_id,
                    session_id=session_id,
                    observation=observation,
                    mode="enabled",
                )
                if excluded_message_ids:
                    # During the first materialization there is no prior safe
                    # V2 service to read.  Treat the empty result as
                    # authoritative instead of falling back to potentially
                    # stale legacy memory containing the mutated source.
                    safe["status"] = "recalled"
                return safe, ""
            observation, execution, projection = service.observe_with_trace(
                query_text,
                reference_date=reference_date,
                current_message_id=current_message_id,
                excluded_message_ids=excluded_message_ids,
                context_policy=RecallContextPolicy(inline_original_images=True, private_dialogue=True)
                if chat_images is not None and session_id else None,
            )
        primary_rerank_info: dict[str, object] = {}
        if (chat_images is not None and session_id and current_message_id
                and _should_run_event_rerank(query_text, execution, projection)):
            # External I/O stays outside the lock used by source edits and index warmup.
            from .event_rerank import refine_events
            started = perf_counter()
            refined, info = refine_events(execution, projection)
            if info:
                with _service_lock:
                    if (_service_states.get(configured) is not state or
                            _source_quarantine_message_ids.intersection(projection.rendered_source_message_ids)):
                        return {"status": "recalled", "injected": False, "rendered_hit_count": 0,
                                "event_rerank": {**info, "status": "source_changed"}}, ""
                primary_rerank_info = dict(info)
                projection = refined
                observation = replace(observation, event_rerank=info, rendered_chars=len(projection.text),
                                      rendered_hit_count=projection.rendered_hit_count,
                                      duration_ms=observation.duration_ms + (perf_counter() - started) * 1000)
        if (chat_images is not None and session_id and current_message_id
                and _eligible_for_night_window_fallback(
                    observation, execution, projection, primary_rerank_info, query_text, reference_date
                )):
            from .event_rerank import refine_events
            fb_started = perf_counter()
            target_date = execution.query.date_from
            original_hours = tuple(execution.query.required_report_hours or ())
            fb_meta: dict[str, object] = {
                "triggered": True,
                "date": target_date,
                "original_hours": list(original_hours),
            }
            fb_obs: ContextShadowObservation | None = None
            fb_exec: ShadowRecallExecution | None = None
            fb_proj: RecallContextProjection | None = None
            with _service_lock:
                if _service_states.get(configured) is state:
                    fb_excluded = tuple(dict.fromkeys((
                        *_source_quarantine_message_ids,
                        *(str(message_id) for message_id in exclude_message_ids if str(message_id)),
                    )))
                    default_policy = RecallContextPolicy()
                    fb_total_budget = max(600, default_policy.max_total_chars - _OUT_OF_WINDOW_HEADER_RESERVE)
                    fb_obs, fb_exec, fb_proj = service.observe_with_trace(
                        query_text,
                        reference_date=reference_date,
                        current_message_id=current_message_id,
                        excluded_message_ids=fb_excluded,
                        context_policy=RecallContextPolicy(
                            max_summary_chars=min(default_policy.max_summary_chars, fb_total_budget),
                            max_total_chars=fb_total_budget,
                            inline_original_images=True,
                            private_dialogue=True,
                        ),
                        relax_required_hours=True,
                        update_session_cache=False,
                    )
            fb_outcome = "aborted"
            if fb_obs is not None:
                if fb_obs.status == "observed" and fb_exec and fb_proj and fb_proj.rendered_hit_count > 0:
                    fb_refined, fb_info = refine_events(fb_exec, fb_proj, relaxed_fallback=True)
                    if (
                        fb_info.get("status") == "ranked"
                        and fb_info.get("kept", 0) > 0
                        and fb_refined.rendered_hit_count > 0
                        and fb_refined.text
                    ):
                        with _service_lock:
                            if (_service_states.get(configured) is not state or
                                    _source_quarantine_message_ids.intersection(fb_refined.rendered_source_message_ids)):
                                return {
                                    "status": "recalled",
                                    "injected": False,
                                    "rendered_hit_count": 0,
                                    "event_rerank": {
                                        **fb_info,
                                        "status": "source_changed",
                                        "night_fallback": {**fb_meta, "outcome": "source_changed"},
                                    },
                                }, ""
                            get_recall_session_cache().store(
                                (current_message_id,),
                                query_text=query_text,
                                execution=fb_exec,
                                limit=20,
                                source_detail_requested=(
                                    fb_exec.routing.needs_source_detail if fb_exec.routing else False
                                ),
                                origin="automatic",
                            )
                        fb_refined, oow_times = _annotate_out_of_window_projection(
                            fb_exec,
                            fb_refined,
                            service=service,
                            target_date=target_date,
                            original_hours=original_hours,
                        )
                        fb_duration_ms = round((perf_counter() - fb_started) * 1000)
                        merged_rerank = {
                            **fb_info,
                            "primary_rerank": primary_rerank_info,
                            "night_fallback": {
                                **fb_meta,
                                "outcome": "rescued",
                                "out_of_window_times": oow_times,
                                "fallback_candidates": fb_info.get("candidates", 0),
                                "fallback_kept": fb_info.get("kept", 0),
                                "fallback_top_scores": fb_info.get("top_scores", []),
                                "fallback_input_tokens": fb_info.get("input_tokens"),
                                "fallback_duration_ms": fb_duration_ms,
                            },
                        }
                        execution = fb_exec
                        projection = fb_refined
                        observation = replace(
                            fb_obs,
                            event_rerank=merged_rerank,
                            rendered_chars=len(projection.text),
                            rendered_hit_count=projection.rendered_hit_count,
                            truncated=projection.truncated,
                            duration_ms=observation.duration_ms + (perf_counter() - fb_started) * 1000,
                        )
                        fb_outcome = "rescued"
                    else:
                        fb_outcome = "rerank_unavailable" if fb_info.get("status") == "local" else "empty"
                        fallback_note = {
                            **fb_meta,
                            "outcome": fb_outcome,
                            "fallback_candidates": fb_info.get("candidates", fb_proj.rendered_hit_count),
                            "fallback_kept": fb_info.get("kept", 0),
                            "fallback_top_scores": fb_info.get("top_scores", []),
                            "fallback_reason": fb_info.get("reason", ""),
                            "fallback_duration_ms": round((perf_counter() - fb_started) * 1000),
                        }
                        observation = replace(
                            observation,
                            event_rerank={**primary_rerank_info, "night_fallback": fallback_note},
                            duration_ms=observation.duration_ms + (perf_counter() - fb_started) * 1000,
                        )
                else:
                    fb_outcome = "empty" if fb_obs.status == "observed" else fb_obs.status
                    fallback_note = {
                        **fb_meta,
                        "outcome": fb_outcome,
                        "fallback_candidates": 0,
                        "fallback_kept": 0,
                        "fallback_duration_ms": round((perf_counter() - fb_started) * 1000),
                    }
                    observation = replace(
                        observation,
                        event_rerank={**primary_rerank_info, "night_fallback": fallback_note},
                        duration_ms=observation.duration_ms + (perf_counter() - fb_started) * 1000,
                    )
        if (chat_images is not None and session_id and current_message_id and execution and projection
                and projection.text and not projection.evidence_included):
            import sqlite3
            from .recall_evidence import attach_top_hit_verbatim_evidence
            try:
                attached_proj, attached_bundle = attach_top_hit_verbatim_evidence(
                    service.source, execution, projection
                )
            except (OSError, sqlite3.Error, ValueError, RuntimeError):
                attached_proj, attached_bundle = projection, execution.evidence
            if attached_proj.evidence_included:
                quarantined = False
                with _service_lock:
                    if (_service_states.get(configured) is not state
                            or _source_quarantine_message_ids.intersection(attached_proj.rendered_source_message_ids)):
                        quarantined = True
                if not quarantined:
                    projection = attached_proj
                    execution = replace(execution, evidence=attached_bundle)
                    observation = replace(
                        observation,
                        evidence_expanded=True,
                        rendered_chars=len(projection.text),
                    )
        echo_observation = {}
        if projection is not None:
            count = sum(layer == "affect" for layer in projection.rendered_layers)
            echo_observation = {"status": "historical_affect" if count else "not_requested", "count": count}
        safe = _record_trace(
            query_text,
            reference_date=reference_date,
            current_message_id=current_message_id,
            session_id=session_id,
            observation=observation,
            execution=execution,
            projection=projection,
            index_version=(
                ROUTING_VERSION
                + (
                    f"+semantic:{service.semantic_index.model_id}"
                    if service.semantic_index is not None
                    else ""
                )
            ),
            mode="enabled",
            memory_echo=echo_observation,
        )
        if observation.status != "observed" or projection is None:
            return safe, ""
        safe["status"] = "recalled"
        safe["injected"] = bool(projection.text)
        safe["memory_echo"] = echo_observation
        if chat_images is not None and session_id:
            safe["diary_ids"] = [key for layer, key in projection.rendered_documents if layer == 'diary']
        if chat_images is not None and session_id and projection.text and projection.rendered_anchor_message_ids:
            from chat_image_retention import read_original_chat_images
            images, missing = read_original_chat_images(
                service.source.db_path, session_id, projection.rendered_anchor_message_ids)
            chat_images.extend(images)
            if missing:
                return safe, projection.text + '\n' + missing
        return safe, projection.text
    except Exception as exc:
        observation = ContextShadowObservation(
            status="error",
            error_type=type(exc).__name__,
        )
        return (
            _record_trace(
                query_text,
                reference_date=reference_date,
                current_message_id=current_message_id,
                session_id=session_id,
                observation=observation,
                mode="enabled",
            ),
            "",
        )


def search_memory_v2_from_environment(
    query_text: str,
    *,
    reference_date: date,
    limit: int = 20,
    include_source_detail: bool = False,
    session_id: str = "",
    current_message_id: str = "",
    turn_id: str = "",
    active_plan: ActiveQueryPlan | None = None,
    stage_metrics: Mapping[str, object] | None = None,
) -> tuple[dict[str, object], str]:
    """Run AI's active deep search over the same summary index as auto recall.

    This is a read-only tool boundary, not another memory authority.  It uses a
    larger presentation budget than automatic injection and opens one exact
    source neighborhood only when the caller explicitly requests details.
    """

    bounded_limit = max(1, min(int(limit), 20))
    requested_detail = bool(include_source_detail) or route_recall_query(
        query_text, reference_date=reference_date
    ).needs_source_detail

    def finish(observation: dict[str, object], text: str) -> tuple[dict[str, object], str]:
        if stage_metrics is not None:
            observation = {**observation, "stage_search": {
                key: stage_metrics[key]
                for key in ("source", "branch_count")
                if key in stage_metrics
            }}
        try:
            from .trace_store import get_default_trace_store, trace_enabled

            if trace_enabled() and current_message_id:
                get_default_trace_store().append_search_attempt_by_user_message(
                    user_message_id=current_message_id,
                    session_id=session_id,
                    query_text=query_text,
                    include_source_detail=requested_detail,
                    requested_limit=bounded_limit,
                    reused=bool(observation.get("cache_hit")),
                    status=str(observation.get("status") or "error"),
                    metrics=observation,
                    projection_text=text,
                )
        except Exception:
            pass
        return observation, text

    if not _enabled():
        return finish({"status": "disabled", "injected": False}, "")
    configured = _configured_paths()
    if configured is None:
        return finish({"status": "not_configured", "injected": False}, "")
    try:
        stage_fallback = ""
        if active_plan is not None:
            from .active_multi_recall import search_active_stages

            state = _ensure_warmup(configured)
            with _service_lock:
                current = _service_states.get(configured)
                if current is not state:
                    return finish({"status": "warming", "injected": False}, "")
                service = (
                    state.service
                    if state.status == "ready"
                    else state.previous_service if state.status == "warming" else None
                )
                if service is None:
                    return finish({
                        "status": "warming" if state.status == "warming" else "error",
                        "injected": False,
                        "error_type": state.error_type,
                    }, "")
            try:
                staged = search_active_stages(
                    service.index,
                    service.source,
                    query_text,
                    active_plan,
                    reference_date=reference_date,
                    current_message_id=current_message_id,
                    excluded_message_ids=tuple(_source_quarantine_message_ids),
                    limit=bounded_limit,
                    include_source_detail=requested_detail,
                )
            except Exception as exc:
                stage_fallback = f"error:{type(exc).__name__}"
            else:
                if staged.text:
                    from .recall_affect import append_recall_echo
                    staged_projection = RecallContextProjection(
                        text=staged.text, rendered_hit_count=staged.selected_hit_count,
                        rendered_layers=("event",), rendered_documents=(),
                        evidence_included=staged.evidence_expanded, truncated=staged.truncated,
                        hard_char_limit=50_000, rendered_event_ids=staged.rendered_event_ids,
                        rendered_event_documents=staged.rendered_event_documents,
                        echo_event_ids=staged.echo_event_ids,
                    )
                    staged_projection, echo_observation = append_recall_echo(service, staged_projection)
                    return finish({**staged.safe_observation(), "memory_echo": echo_observation,
                                   "selected_source_message_ids": list(staged.rendered_source_message_ids),
                                   "image_source_message_ids": list(staged.rendered_anchor_message_ids),
                                   "rendered_chars": len(staged_projection.text)}, staged_projection.text)
                stage_fallback = "no_hits"

        cache = get_recall_session_cache()
        state = _ensure_warmup(configured)
        with _service_lock:
            current = _service_states.get(configured)
            if current is not state:
                return finish({"status": "warming", "injected": False}, "")
            service = (
                state.service
                if state.status == "ready"
                else state.previous_service if state.status == "warming" else None
            )
            if service is None:
                return finish({
                    "status": "warming" if state.status == "warming" else "error",
                    "injected": False,
                    "error_type": state.error_type,
                }, "")
            policy = RecallContextPolicy(
                max_hits=bounded_limit,
                max_summary_chars=48_000,
                max_evidence_chars=1_100,
                max_total_chars=50_000,
                require_query_support=False,
            )
            # Share the source lifecycle lock: invalidation cannot occur between
            # lookup and projection and leave a detached stale cache entry here.
            cached = cache.lookup(
                (current_message_id, turn_id),
                query_text=query_text,
                limit=bounded_limit,
                source_detail_requested=requested_detail,
            )
            if cached is not None and cached.execution.query.automatic:
                cached = None  # A deep search must not inherit automatic admission losses.
            if cached is not None:
                execution = cached.execution
                projection = build_recall_context(
                    execution.result,
                    execution.evidence,
                    policy=policy,
                )
            else:
                execution, projection = service.search_with_projection(
                    query_text,
                    reference_date=reference_date,
                    current_message_id=current_message_id,
                    excluded_message_ids=tuple(_source_quarantine_message_ids),
                    limit=bounded_limit,
                    force_source_detail=(True if include_source_detail else None),
                    context_policy=policy,
                    automatic=False,
                )
                cache.store(
                    (current_message_id, turn_id),
                    query_text=query_text,
                    execution=execution,
                    limit=bounded_limit,
                    source_detail_requested=requested_detail,
                    origin="active",
                )
        from .recall_affect import append_recall_echo
        projection, echo_observation = append_recall_echo(service, projection)
        original_text = projection.text
        text = original_text.replace(
            "[你想起的相关经历｜本轮只呈现与眼前内容最相关的部分]",
            "[你进一步翻到的相关记忆]",
            1,
        )
        if text and text == original_text:
            text = "[你进一步翻到的相关记忆]\n\n" + text
        return finish({
            "status": "recalled" if text else "no_hits",
            "injected": bool(text),
            "multi_stage_fallback": stage_fallback,
            "cache_hit": cached is not None,
            "reused_from": cached.origin if cached is not None else "",
            "candidate_count": execution.result.candidate_count,
            "evaluated_count": execution.result.evaluated_count or 0,
            "returned_count": len(execution.result.hits),
            "rendered_hit_count": projection.rendered_hit_count,
            "rendered_chars": len(text),
            "semantic_available": execution.result.semantic_available,
            "semantic_status": execution.result.semantic_status,
            "evidence_expanded": execution.evidence.expanded,
            "truncated": projection.truncated,
            "memory_echo": echo_observation,
            "selected_source_message_ids": list(projection.rendered_source_message_ids),
            "image_source_message_ids": list(projection.rendered_anchor_message_ids),
        }, text)
    except Exception as exc:
        return finish({
            "status": "error",
            "injected": False,
            "error_type": type(exc).__name__,
        }, "")


def reset_context_shadow_services_for_tests() -> None:
    """Close singleton sidecars; intended for isolated tests only."""

    with _service_lock:
        states = list(_service_states.values())
        _service_states.clear()
        _source_quarantine_message_ids.clear()
    get_recall_session_cache().clear()
    services: list[MemoryV2ContextShadow] = []
    seen: set[int] = set()
    for state in states:
        for service in (state.service, state.previous_service):
            if service is not None and id(service) not in seen:
                seen.add(id(service))
                services.append(service)
    for service in services:
        service.close()


__all__ = [
    "ContextShadowObservation",
    "MemoryV2ContextShadow",
    "memory_v2_context_mode",
    "observe_context_shadow_from_environment",
    "quarantine_context_shadow_sources",
    "recall_context_from_environment",
    "search_memory_v2_from_environment",
    "refresh_context_shadow_for_source_commit",
    "refresh_context_shadow_for_source_mutation",
    "refresh_context_shadow_from_environment",
    "recall_service_snapshot",
    "wait_for_recall_warmup",
    "warm_context_shadow_from_environment",
]
