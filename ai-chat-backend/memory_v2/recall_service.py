"""Route, select and open evidence for a Memory V2 recall."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date

from .conversation_source import ConversationSource
from .recall import EventRecallIndex, RecallQuery, RecallResult
from .recall_evidence import (
    RecallEvidenceBundle,
    RecallEvidencePolicy,
    expand_recall_evidence,
)
from .recall_routing import (
    RecallRoutingHints,
    apply_recall_routing_hints,
    route_recall_query,
)
from .recall_query import RecallQueryEnvelope
from .process_reading import search_reading


@dataclass(frozen=True)
class ShadowRecallExecution:
    query: RecallQuery
    routing: RecallRoutingHints
    result: RecallResult
    evidence: RecallEvidenceBundle
    query_envelope: RecallQueryEnvelope | None = None
    material_lanes: tuple[str, ...] = ()

    def routing_observation(self) -> dict[str, object]:
        return {**self.routing.safe_observation(), "material_lanes": list(self.material_lanes),
                "inferred_time_is_filter": (not self.query.automatic or
                    bool(self.material_lanes and self.query.date_from and self.routing.date_from == self.query.date_from)),
                "background_sources": [name for lane, name in
                    (('concern', 'open_loops'), ('cognition', 'cognition_brief')) if lane in self.material_lanes],
                "applied_filters": {"date_from": self.query.date_from,
                                    "date_to": self.query.date_to,
                                    "sort_mode": self.query.sort_mode},
                "query_envelope": self.query_envelope.safe_observation() if self.query_envelope else {}}

    def safe_observation(self) -> dict[str, object]:
        return {
            "routing": self.routing_observation(),
            "query_envelope": (
                self.query_envelope.safe_observation()
                if self.query_envelope is not None
                else {}
            ),
            "candidate_count": self.result.candidate_count,
            "evaluated_count": self.result.evaluated_count,
            "returned_count": len(self.result.hits),
            "semantic_available": self.result.semantic_available,
            "semantic_status": self.result.semantic_status,
            "reading_companion_count": sum(
                len(hit.document.reading_companions) for hit in self.result.hits),
            "reading_seed_count": self.result.reading_seed_count,
            "reading_candidate_count": self.result.reading_candidate_count,
            "reading_evaluated_count": self.result.reading_evaluated_count,
            "evidence": self.evidence.safe_observation(),
        }


def _occasion_reading(index, source, query, result, second_event, limit):
    # Grouping can change a box ID into a thread or activity ID.
    matched = set(query.source_match_box_ids)
    grounded = tuple(hit for hit in result.hits if hit.document.document_id in matched or
                     any('event:' + eid in matched for eid in hit.document.event_ids))
    if not grounded:
        return result
    if not second_event or len(grounded) >= limit:
        return replace(result, hits=grounded)

    from .recall_admission import has_recall_support
    followup = replace(query, text=second_event, variants=(), entity_terms=(), context_text='',
                       support_text='', comparison_text='', speaker_comparison_text='', reply_reference=False,
                       located_box_id='', source_match_box_ids=(), compare_box_passages=True)
    extra = search_reading(index, followup, limit=limit, source=source)
    seen = {eid for h in grounded for eid in h.document.event_ids}
    sources = {mid for h in grounded for mid in h.document.source_message_ids}
    companion = []
    # The specific follow-up gets its best reading and one independent account.
    # Each selected group keeps its established chain and source evidence.
    room = min(2, limit - len(grounded))
    for hit in extra.hits:
        doc = hit.document
        new_sources = set(doc.source_message_ids) - sources
        if doc.source_layer != 'event' or not new_sources or seen.intersection(doc.event_ids) or not has_recall_support(hit):
            continue
        companion.append(hit)
        seen.update(doc.event_ids)
        sources.update(new_sources)
        if len(companion) == room:
            break
    return replace(result, hits=grounded + tuple(companion))


def run_shadow_recall(
    index: EventRecallIndex,
    source: ConversationSource,
    query: RecallQuery,
    *,
    reference_date: date,
    limit: int = 5,
    evidence_policy: RecallEvidencePolicy | None = None,
    force_source_detail: bool | None = None,
    query_envelope: RecallQueryEnvelope | None = None,
    routing: RecallRoutingHints | None = None,
    single_occasion: bool = False,
    second_event: str = "",
) -> ShadowRecallExecution:
    """Route, rank, and optionally open evidence without any model call."""

    routing = routing or route_recall_query(query.text, reference_date=reference_date)
    routed_query = apply_recall_routing_hints(query, routing)
    result = search_reading(index, routed_query, limit=limit, source=source)
    if routed_query.private_dialogue and routed_query.automatic and not routed_query.date_from:
        from .recall_ranking import subject_reading
        result = subject_reading(result, routed_query, source, getattr(index, 'semantic_scorer', None))
    if single_occasion and routed_query.source_match_box_ids:
        result = _occasion_reading(index, source, routed_query, result, second_event, limit)
    evidence = expand_recall_evidence(
        source,
        result.hits,
        needs_source_detail=(
            routing.needs_source_detail
            if force_source_detail is None
            else bool(force_source_detail)
        ),
        policy=evidence_policy,
    )
    return ShadowRecallExecution(
        query=routed_query,
        routing=routing,
        result=result,
        evidence=evidence,
        query_envelope=query_envelope,
    )


__all__ = ["ShadowRecallExecution", "run_shadow_recall"]
