"""Ephemeral process reading, shared by chat, active search and other bodies.

Ranking proposes related records; only persisted threads establish continuity.
There is no model call, graph mutation, completion classifier or new authority.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Sequence

from .recall import (
    EventRecallIndex, RecallDocument, RecallEventNode, RecallHit, RecallQuery,
    RecallResult, _normalized, _query_terms,
)


@dataclass(frozen=True)
class ReadingPoint:
    document: RecallDocument
    node: RecallEventNode
    label: str
    relation: str = "record"


from .state_changes import search_text as progress_text

def occurrence_key(node: RecallEventNode) -> tuple:
    """Unknown occurrence times are not sorted as later developments."""
    value = node.occurred_at if node.temporal_basis != "unresolved" else ""
    try:
        from .source_time import instant
        stamp = instant(value)
    except ValueError:
        return (1, node.reported_at, node.event_id)
    return (0, stamp.timestamp(), node.event_id)


def _match_node(nodes: Sequence[RecallEventNode], terms: Sequence[str]) -> RecallEventNode:
    return max(nodes, key=lambda node: (
        sum(_normalized(term) in _normalized(progress_text(node.summary, node.state_changes)) for term in terms if term),
        len(node.summary) > 0,
        -nodes.index(node),
    ))


def representative_points(hit: RecallHit) -> tuple[ReadingPoint, ...]:
    """First, match and last-known point retain separate clocks and provenance."""
    document = hit.document
    if document.source_layer != "event" or document.recurrence_members:
        return ()
    from .formal_box_policy import VERSION
    formal = any(node.summary_contract == VERSION for node in document.event_nodes)
    def chronological(node):
        if node.summary_contract == VERSION:
            from .source_time import instant
            try:
                return (0, instant(node.reported_at).timestamp(), node.event_id)
            except ValueError:
                return (1, node.reported_at, node.event_id)
        return occurrence_key(node)
    activity_start = {node.activity_id: min(chronological(n) for n in document.event_nodes
                      if n.activity_id == node.activity_id)
                      for node in document.event_nodes if node.activity_id}
    nodes = tuple(sorted(document.event_nodes, key=lambda n:
                  (activity_start[n.activity_id][:2], n.activity_id, n.phase_index, n.event_id)
                  if n.activity_id else (chronological(n)[:2], '', 0, n.event_id)))
    if not nodes:
        return ()
    if document.matched_event_ids:
        matched = set(document.matched_event_ids)
        chosen = set(matched)
        # All phases of a selected same-day activity stay together. Confirmed
        # cross-day chains supply their first and latest nodes independently.
        selected_activities = {n.activity_id for n in nodes if n.event_id in matched and n.activity_id}
        chosen.update(n.event_id for n in nodes if n.activity_id in selected_activities)
        threads = {n.thread_id for n in nodes if n.event_id in chosen and n.thread_id}
        for thread in threads:
            members = [n for n in nodes if n.thread_id == thread]
            known = sorted((n for n in members if n.summary_contract == VERSION or occurrence_key(n)[0] == 0),
                           key=chronological)
            if known:
                chosen.update((known[0].event_id, known[-1].event_id))
        # A chain endpoint can itself be one phase of a continuous activity.
        selected_activities.update(n.activity_id for n in nodes if n.event_id in chosen and n.activity_id)
        chosen.update(n.event_id for n in nodes if n.activity_id in selected_activities)
        from .state_changes import latest_progress_nodes
        chosen.update(latest_progress_nodes(nodes))
        return tuple(ReadingPoint(document, n, '', 'thread' if n.thread_id else 'record')
                     for n in nodes if n.event_id in chosen)
    known = nodes if formal else tuple(node for node in nodes if occurrence_key(node)[0] == 0)
    unknown = () if formal else tuple(node for node in nodes if occurrence_key(node)[0] != 0)
    match = _match_node(nodes, hit.matched_terms)
    picked: dict[str, str] = {}
    if known:
        picked[known[0].event_id] = "起点" if len(known) > 1 else ""
        if match in known:
            picked[match.event_id] = "命中记录"
        # A singleton is a dated record, not a claim about the current state.
        picked[known[-1].event_id] = "最后已知记录" if len(known) > 1 else ""
    from .state_changes import latest_progress_nodes
    progress_ids = latest_progress_nodes(nodes)
    for node in nodes:
        if node.event_id in progress_ids and node.event_id not in picked:
            picked[node.event_id] = '最近明确进展'
    if unknown and (match in unknown or not known):
        unresolved = match if match in unknown else unknown[-1]
        picked[unresolved.event_id] = "发生时间未确定"
    relation = "thread" if document.document_id.startswith("thread:") else "record"
    points = [ReadingPoint(document, node, picked[node.event_id], relation)
              for node in nodes if node.event_id in picked]
    for companion in document.reading_companions:
        # It remains its own document, with its own sources and thread identity.
        child = replace(hit, document=replace(companion, reading_companions=()))
        child_points = representative_points(child)
        known_points = [p for p in child_points if occurrence_key(p.node)[0] == 0]
        if child_points:
            point = known_points[-1] if known_points else child_points[-1]
            points.append(replace(point, label="可能相关记录", relation="candidate"))
    return tuple(points)


def search_reading(index: EventRecallIndex, query: RecallQuery, *, limit=5, source=None) -> RecallResult:
    # Retrieval already searches every box. Unconfirmed similarity is not a
    # second event-chain expansion; it can be selected as its own result.
    result = index.search(query, limit=limit)
    if source is None:
        return result
    from types import SimpleNamespace
    from .source_validation import SourceChanged, nodes_and_proofs, validate_sources
    service = SimpleNamespace(source=source, index=(index if hasattr(index, 'indexes')
                              else SimpleNamespace(indexes=(index,))))
    rejected = set()
    for hit in result.hits:
        if hit.document.source_layer != 'event' or not hit.document.event_ids:
            continue
        try:
            _, proofs = nodes_and_proofs(service, hit.document)
            validate_sources(service, hit.document, proofs)
        except SourceChanged:
            rejected.add(hit.document.document_id)
    return replace(result, hits=tuple(h for h in result.hits if h.document.document_id not in rejected),
                   decisions=tuple(replace(d, decision='eliminated', reason='source_changed')
                                   if d.hit.document.document_id in rejected else d for d in result.decisions))
