"""Read-only Schema v17 episode-node chain recall with per-node source verification."""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from hashlib import sha256
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Mapping, Sequence

from .day_settlement_lineage import (
    effective_event_status_sql,
    effective_event_thread_status_sql,
    has_event_thread_status_log,
)
from .episode_node_chains import EpisodeNodeGraph
from .episode_node_overlap import overlay_box_chain, resolve_legacy_overlap
from .formal_box_nodes import speaker_text, verify_node_sources
from .material_readers import Material
from .recall_context import (
    RecallContextPolicy,
    RecallContextProjection,
    build_recall_context,
)
from .source_time import instant

EPISODE_NODE_RECALL_ENV = "MIRROW_MEMORY_V2_EPISODE_NODE_RECALL"
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})

OUTCOME_PHASES = frozenset({"取消", "结束", "更正"})
PLAN_PHASE = "计划"
START_PHASE = "开始"
_SIBLING_REPLACEMENT_PHASES = frozenset({"计划", "更正"})

DEFAULT_DIRECT_THRESHOLD = 0.55
START_QUERY_DIRECT_THRESHOLD = 0.53
FREQUENCY_FALLBACK_THRESHOLD = 0.58
DIRECT_BOX_MIN_SIM = 0.45
DIRECT_BOX_BOOST = 0.08
AMBIGUOUS_MARGIN = 0.025
SIBLING_QUERY_MIN_SIM = 0.42
SIBLING_MATTER_MIN_SIM = 0.48
START_COMPANION_WINDOW_DAYS = 7
START_COMPANION_QUERY_MIN_SIM = 0.46
START_COMPANION_DIRECT_QUERY_MIN_SIM = 0.52
START_COMPANION_TOPIC_MIN_SIM = 0.55
MAX_UNANCHORED_EVENTS_WITH_NODE_HIT = 6

ELIGIBLE_EPISODE_LANES = frozenset({"event", "outcome", "detail", "dated_event", "episode_count"})

_SENTENCE_SPLIT_RE = re.compile(r"[？?！!。；;\n]+")
_TOPIC_CONNECTOR_SPLIT_RE = re.compile(
    r"[，,]\s*(?=(?:另外|顺便|还有|对了|话说)(?:\s|[，,]|[^，,？?！!。；;\n]{2,}))"
)
_START_QUERY_RE = re.compile(
    r"什么时候开始|什么时候来|哪天来|几号来|哪天开始|什么时候起|最早|起初|开头|一开始|第一天"
)


def episode_node_recall_enabled() -> bool:
    """Return True unless MIRROW_MEMORY_V2_EPISODE_NODE_RECALL explicitly disables node recall."""
    raw = os.environ.get(EPISODE_NODE_RECALL_ENV, "").strip().casefold()
    if not raw:
        return True
    return raw not in _FALSE_VALUES


@dataclass(frozen=True)
class EpisodeNodeReadModel:
    """Cached SQLite-versioned graph of active episode nodes and confirmed legacy overlap."""

    has_nodes: bool
    nodes_by_id: dict[str, dict[str, Any]]
    chains_by_root: dict[str, tuple[str, ...]]
    root_by_node: dict[str, str]
    link_by_child: dict[str, dict[str, Any]]
    nodes_by_box: dict[str, tuple[str, ...]]
    old_paths: dict[str, tuple[str, ...]]
    box_summaries: dict[str, str]
    confirmed_overlap: dict[str, str]
    overlap_by_chain: dict[str, tuple[str, ...]]
    prewarmed_bodies: dict[str, str] = field(default_factory=dict)
    prewarmed_spans: dict[str, tuple[tuple[str, int, int], ...]] = field(default_factory=dict)
    box_source_ids: dict[str, tuple[str, ...]] = field(default_factory=dict)
    box_source_specs: dict[str, tuple[tuple[str, int | None, int | None, str, str], ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class EpisodeNodeSelection:
    """Turn-scoped selection and rendered materials from verified episode-node chains."""

    materials: tuple[Material, ...]
    selected_roots: tuple[str, ...]
    covered_boxes: frozenset[str]


_EMPTY_READ_MODEL = EpisodeNodeReadModel(
    has_nodes=False,
    nodes_by_id={},
    chains_by_root={},
    root_by_node={},
    link_by_child={},
    nodes_by_box={},
    old_paths={},
    box_summaries={},
    confirmed_overlap={},
    overlap_by_chain={},
)


def _message_reader(service):
    source = getattr(service, "source", None)
    if source is None:
        return None
    reader = getattr(source, "read_message_ids", None)
    if reader is not None:
        return reader
    chat = getattr(source, "chat", None)
    return getattr(chat, "read_message_ids", None) if chat is not None else None


def _fetch_messages_by_ids(service, message_ids: Sequence[str]) -> dict[str, Any]:
    reader = _message_reader(service)
    if reader is None:
        return {}
    unique_ids = tuple(dict.fromkeys(str(mid).strip() for mid in message_ids if str(mid or "").strip()))
    if not unique_ids:
        return {}
    by_id: dict[str, Any] = {}
    for offset in range(0, len(unique_ids), 500):
        chunk = unique_ids[offset : offset + 500]
        for msg in reader(chunk):
            by_id[msg.message_id] = msg
    return by_id


def _node_body(node: Mapping[str, Any], verified_text: str) -> str:
    matter = str(node.get("matter") or "").strip()
    return f"{matter} {verified_text}".strip() if matter and matter not in verified_text else (verified_text or matter)


def _render_verified_text(anchors: list[dict] | tuple[dict, ...], messages_by_id: Mapping[str, Any]) -> str:
    chat_text = speaker_text(anchors, messages_by_id).strip()
    if chat_text:
        return chat_text
    direct_parts = [
        messages_by_id[a["message_id"]].content[int(a["span_start"]) : int(a["span_end"])]
        for a in anchors
        if a.get("direct") and a["message_id"] in messages_by_id
    ]
    if direct_parts:
        return "\n".join(part.strip() for part in direct_parts if part.strip())
    all_parts = [
        messages_by_id[a["message_id"]].content[int(a["span_start"]) : int(a["span_end"])]
        for a in anchors
        if a["message_id"] in messages_by_id
    ]
    return "\n".join(part.strip() for part in all_parts if part.strip())


def _is_box_mode_node(anchors: list[dict] | tuple[dict, ...]) -> bool:
    return bool(anchors) and any(str(a.get("mode") or "") == "box" for a in anchors)


def _verify_box_source_specs(
    specs: Sequence[tuple[str, int | None, int | None, str, str]],
    messages_by_id: Mapping[str, Any],
    *,
    anchor_mids: set[str] | frozenset[str],
    excluded: set[str] | frozenset[str] = frozenset(),
    anchor_ts: datetime | None = None,
) -> bool:
    """Verify every recorded source belonging to a single-matter box against live authority rows."""
    if not specs:
        return False
    for mid, span_start, span_end, span_digest, content_digest in specs:
        if not mid or mid in excluded:
            return False
        msg = messages_by_id.get(mid)
        if msg is None:
            return False
        if anchor_ts is not None and instant(msg.timestamp) >= anchor_ts:
            return False
        if span_digest:
            if span_start is None or span_end is None or not (0 <= span_start < span_end <= len(msg.content)):
                return False
            if sha256(msg.content[span_start:span_end].encode("utf-8")).hexdigest() != span_digest:
                return False
        elif content_digest:
            if sha256(msg.content.encode("utf-8")).hexdigest() != content_digest:
                return False
        elif mid not in anchor_mids:
            return False
    return True


def _render_node_verified_text(
    node: Mapping[str, Any],
    anchors: list[dict] | tuple[dict, ...],
    messages_by_id: Mapping[str, Any],
    *,
    box_summaries: Mapping[str, str],
    box_source_ids: Mapping[str, tuple[str, ...]],
    nodes_by_box: Mapping[str, tuple[str, ...]],
    box_source_specs: Mapping[str, tuple[tuple[str, int | None, int | None, str, str], ...]] | None = None,
    excluded: set[str] | frozenset[str] = frozenset(),
    anchor_ts: datetime | None = None,
) -> str:
    """Render verified excerpts for legacy nodes, or strictly verified box summaries for mode=='box'."""
    if not _is_box_mode_node(anchors):
        return _render_verified_text(anchors, messages_by_id)
    verified_span_text = _render_verified_text(anchors, messages_by_id)
    if not verified_span_text:
        return ""
    event_id = str(node.get("event_id") or "")
    box_summary = str(box_summaries.get(event_id) or "").strip()
    anchor_mids = {str(a.get("message_id") or "") for a in anchors if a.get("message_id")}
    all_box_sources_verified = False
    if bool(box_summary) and len(nodes_by_box.get(event_id, ())) == 1:
        specs = (box_source_specs or {}).get(event_id, ())
        if specs:
            all_box_sources_verified = _verify_box_source_specs(
                specs,
                messages_by_id,
                anchor_mids=anchor_mids,
                excluded=excluded,
                anchor_ts=anchor_ts,
            )
        else:
            src_ids = box_source_ids.get(event_id, ())
            all_box_sources_verified = bool(src_ids) and all(
                mid in anchor_mids
                and mid in messages_by_id
                and mid not in excluded
                and (anchor_ts is None or instant(messages_by_id[mid].timestamp) < anchor_ts)
                for mid in src_ids
            )
    if all_box_sources_verified:
        return box_summary
    if len(verified_span_text) > 600 and not speaker_text(anchors, messages_by_id).strip():
        return verified_span_text[:599].rstrip() + "…"
    return verified_span_text


def _connect_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def _cache_key(service) -> tuple:
    path_stats = []
    for raw_path in getattr(service, "memory_paths", ()):
        path = Path(raw_path)
        st = path.stat()
        wal = Path(f"{path}-wal")
        wal_st = wal.stat() if wal.exists() else None
        path_stats.append(
            (
                str(path),
                st.st_mtime_ns,
                st.st_size,
                wal_st.st_mtime_ns if wal_st else 0,
                wal_st.st_size if wal_st else 0,
            )
        )
    scorer = getattr(service, "semantic_index", None)
    return (tuple(path_stats), id(scorer) if scorer is not None else 0)


def load_episode_node_read_model(service) -> EpisodeNodeReadModel:
    """Load and cache the Schema v17 node graph and overlap mapping for the current DB state."""
    key = _cache_key(service)
    cached = getattr(service, "_episode_node_read_cache", None)
    if cached is not None and cached[0] == key:
        return cached[1]

    nodes_by_id: dict[str, dict[str, Any]] = {}
    chains_by_root: dict[str, tuple[str, ...]] = {}
    root_by_node: dict[str, str] = {}
    link_by_child: dict[str, dict[str, Any]] = {}
    nodes_by_box_list: dict[str, list[str]] = defaultdict(list)
    old_paths_list: dict[str, list[str]] = defaultdict(list)
    box_summaries: dict[str, str] = {}
    box_source_ids_list: dict[str, list[str]] = defaultdict(list)
    box_source_specs_list: dict[str, list[tuple[str, int | None, int | None, str, str]]] = defaultdict(list)
    seen_specs_by_event: dict[str, set[tuple[str, int | None, int | None, str, str]]] = defaultdict(set)

    for raw_path in getattr(service, "memory_paths", ()):
        path = Path(raw_path)
        with closing(_connect_ro(path)) as conn:
            tables = {
                str(row[0])
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "episode_nodes" not in tables:
                continue
            if conn.execute("SELECT 1 FROM episode_nodes LIMIT 1").fetchone() is None:
                continue

            namespaces = [
                str(row[0])
                for row in conn.execute("SELECT DISTINCT source_namespace FROM episode_nodes").fetchall()
            ]
            has_nodes_in_db = False
            for ns in namespaces:
                graph = EpisodeNodeGraph(conn, source_namespace=ns)
                if not graph.nodes:
                    continue
                has_nodes_in_db = True
                for nid, item in graph.nodes.items():
                    nodes_by_id[nid] = item
                    box_id = str(item.get("event_id") or "")
                    if box_id and nid not in nodes_by_box_list[box_id]:
                        nodes_by_box_list[box_id].append(nid)
                link_by_child.update(graph.link_by_child)
                for nid in graph.nodes:
                    if nid not in graph.prev_by_child:
                        chain = tuple(graph.walk(nid, after=True))
                        chains_by_root[nid] = chain
                        for member_id in chain:
                            root_by_node[member_id] = nid

            if not has_nodes_in_db:
                continue

            event_status_sql = effective_event_status_sql("e")
            thread_status_sql = effective_event_thread_status_sql(
                "t", status_log_available=has_event_thread_status_log(conn)
            )
            for row in conn.execute(
                "SELECT te.thread_id, te.event_id "
                "FROM thread_events te "
                "JOIN event_threads t ON t.id = te.thread_id "
                "JOIN events e ON e.id = te.event_id "
                f"WHERE {thread_status_sql} = 'active' AND {event_status_sql} = 'active' "
                "ORDER BY te.thread_id, te.sequence_no, te.event_id"
            ).fetchall():
                tid = str(row["thread_id"])
                eid = str(row["event_id"])
                if eid not in old_paths_list[tid]:
                    old_paths_list[tid].append(eid)

            for row in conn.execute(
                f"SELECT e.id, e.summary FROM events e WHERE {event_status_sql} = 'active'"
            ).fetchall():
                box_summaries[str(row["id"])] = str(row["summary"] or "")

            has_ebs = "encoding_batch_sources" in tables
            ebs_join = (
                "LEFT JOIN encoding_batch_sources ebs ON ebs.batch_id = e.batch_id AND ebs.message_id = es.message_id "
                if has_ebs
                else ""
            )
            cd_select = "COALESCE(ebs.content_digest, '') AS content_digest" if has_ebs else "'' AS content_digest"
            for row in conn.execute(
                "SELECT es.event_id, es.message_id, es.span_start, es.span_end, "
                f"COALESCE(es.span_digest, '') AS span_digest, {cd_select} "
                "FROM event_sources es "
                "JOIN events e ON e.id = es.event_id "
                f"{ebs_join}"
                f"WHERE EXISTS (SELECT 1 FROM episode_nodes n WHERE n.event_id = es.event_id) "
                f"AND {event_status_sql} = 'active' "
                "ORDER BY es.event_id, es.source_order"
            ).fetchall():
                eid = str(row["event_id"])
                mid = str(row["message_id"])
                if mid and mid not in box_source_ids_list[eid]:
                    box_source_ids_list[eid].append(mid)
                if mid:
                    span_start = int(row["span_start"]) if row["span_start"] is not None else None
                    span_end = int(row["span_end"]) if row["span_end"] is not None else None
                    spec = (mid, span_start, span_end, str(row["span_digest"] or ""), str(row["content_digest"] or ""))
                    if spec not in seen_specs_by_event[eid]:
                        seen_specs_by_event[eid].add(spec)
                        box_source_specs_list[eid].append(spec)

    if not nodes_by_id:
        model = _EMPTY_READ_MODEL
        service._episode_node_read_cache = (key, model)
        return model

    # Populate node descriptions from verified source text when available for Rule-2 overlap checks.
    box_source_ids = {eid: tuple(mids) for eid, mids in box_source_ids_list.items()}
    box_source_specs = {eid: tuple(specs) for eid, specs in box_source_specs_list.items()}
    nodes_by_box = {bid: tuple(nids) for bid, nids in nodes_by_box_list.items()}
    all_mids = [
        str(anchor["message_id"])
        for node in nodes_by_id.values()
        for anchor in node.get("anchors") or ()
        if anchor.get("message_id")
    ] + [
        mid
        for mids in box_source_ids.values()
        for mid in mids
    ] + [
        spec[0]
        for specs in box_source_specs.values()
        for spec in specs
    ]
    messages_by_id = _fetch_messages_by_ids(service, all_mids) if all_mids else {}
    overlap_nodes: dict[str, dict[str, Any]] = {}
    prewarm_bodies: list[str] = []
    prewarmed_bodies: dict[str, str] = {}
    prewarmed_spans: dict[str, tuple[tuple[str, int, int], ...]] = {}
    for nid, node in nodes_by_id.items():
        enriched = dict(node)
        anchors = node.get("anchors") or ()
        if messages_by_id and verify_node_sources(anchors, messages_by_id):
            vtext = _render_node_verified_text(
                node,
                anchors,
                messages_by_id,
                box_summaries=box_summaries,
                box_source_ids=box_source_ids,
                nodes_by_box=nodes_by_box,
                box_source_specs=box_source_specs,
            )
            enriched["verified_text"] = vtext
            if vtext:
                body = _node_body(node, vtext)
                prewarm_bodies.append(body)
                prewarmed_bodies[nid] = body
        spans = tuple(
            (str(anchor["message_id"]), int(anchor["span_start"]), int(anchor["span_end"]))
            for anchor in anchors
            if anchor.get("message_id")
            and anchor.get("span_start") is not None
            and anchor.get("span_end") is not None
        )
        if spans:
            prewarmed_spans[nid] = spans
        overlap_nodes[nid] = enriched

    scorer = getattr(service, "semantic_index", None)
    if prewarm_bodies and hasattr(scorer, "prewarm_texts"):
        scorer.prewarm_texts(prewarm_bodies, persist=True)

    old_paths = {tid: tuple(eids) for tid, eids in old_paths_list.items()}
    confirmed_overlap, _ = resolve_legacy_overlap(
        old_paths,
        chains_by_root,
        overlap_nodes,
        box_summaries,
        scorer,
    )
    overlap_by_chain_list: dict[str, list[str]] = defaultdict(list)
    for legacy_tid, chain_root in confirmed_overlap.items():
        overlap_by_chain_list[chain_root].append(legacy_tid)
    overlap_by_chain = {root: tuple(sorted(tids)) for root, tids in overlap_by_chain_list.items()}

    model = EpisodeNodeReadModel(
        has_nodes=True,
        nodes_by_id=nodes_by_id,
        chains_by_root=chains_by_root,
        root_by_node=root_by_node,
        link_by_child=link_by_child,
        nodes_by_box=nodes_by_box,
        old_paths=old_paths,
        box_summaries=box_summaries,
        confirmed_overlap=confirmed_overlap,
        overlap_by_chain=overlap_by_chain,
        prewarmed_bodies=prewarmed_bodies,
        prewarmed_spans=prewarmed_spans,
        box_source_ids=box_source_ids,
        box_source_specs=box_source_specs,
    )
    service._episode_node_read_cache = (key, model)
    return model


def _verify_turn_nodes(
    service,
    model: EpisodeNodeReadModel,
    *,
    before: datetime,
    today: str,
    excluded: set[str],
    exclude_active_dates: Sequence[str],
    anchor=None,
    candidate_node_ids: set[str] | frozenset[str] | None = None,
) -> tuple[dict[str, dict[str, Any]], set[str], set[str]]:
    """Verify node sources against live authority messages and propagate outcome-loss taints."""
    excluded_dates = set(exclude_active_dates)
    anchor_ts = instant(anchor.timestamp) if anchor is not None and getattr(anchor, "timestamp", "") else None

    in_cutoff_ids: list[str] = []
    needed_mids: list[str] = []
    for nid, node in model.nodes_by_id.items():
        if candidate_node_ids is not None and nid not in candidate_node_ids:
            continue
        active_date = str(node.get("active_date") or "")
        if not active_date or active_date >= today or active_date in excluded_dates:
            continue
        reported_at = str(node.get("reported_at") or "")
        if not reported_at or instant(reported_at) > before:
            continue
        in_cutoff_ids.append(nid)
        for a in node.get("anchors") or ():
            mid = str(a.get("message_id") or "")
            if mid:
                needed_mids.append(mid)
        for mid in model.box_source_ids.get(str(node.get("event_id") or ""), ()):
            if mid:
                needed_mids.append(mid)
        for spec in model.box_source_specs.get(str(node.get("event_id") or ""), ()):
            if spec[0]:
                needed_mids.append(spec[0])

    messages_by_id = _fetch_messages_by_ids(service, needed_mids) if needed_mids else {}
    in_cutoff_set = set(in_cutoff_ids)
    valid_nodes: dict[str, dict[str, Any]] = {}
    invalid_in_cutoff: set[str] = set()

    for nid in in_cutoff_ids:
        node = model.nodes_by_id[nid]
        anchors = node.get("anchors") or ()
        mids = tuple(dict.fromkeys(str(a["message_id"]) for a in anchors if a.get("message_id")))
        if not mids or any(mid in excluded for mid in mids):
            invalid_in_cutoff.add(nid)
            continue
        if not verify_node_sources(anchors, messages_by_id):
            invalid_in_cutoff.add(nid)
            continue
        if anchor_ts is not None:
            if any(instant(messages_by_id[mid].timestamp) >= anchor_ts for mid in mids):
                invalid_in_cutoff.add(nid)
                continue
        vtext = _render_node_verified_text(
            node,
            anchors,
            messages_by_id,
            box_summaries=model.box_summaries,
            box_source_ids=model.box_source_ids,
            nodes_by_box=model.nodes_by_box,
            box_source_specs=model.box_source_specs,
            excluded=excluded,
            anchor_ts=anchor_ts,
        )
        if not vtext:
            invalid_in_cutoff.add(nid)
            continue
        body = _node_body(node, vtext)
        enriched = dict(node)
        enriched["verified_text"] = vtext
        enriched["body"] = body
        enriched["message_ids"] = mids
        valid_nodes[nid] = enriched

    # Atomic plan-outcome / supersession guard:
    # Losing live evidence of a later outcome or correction suppresses earlier claims on that chain.
    tainted: set[str] = set()
    for chain_ids in model.chains_by_root.values():
        for idx, nid in enumerate(chain_ids):
            if nid not in in_cutoff_set:
                continue
            phase = str(model.nodes_by_id[nid].get("phase") or "")
            if nid in invalid_in_cutoff and phase in OUTCOME_PHASES:
                tainted.update(chain_ids[:idx])

    return valid_nodes, invalid_in_cutoff, tainted


def _split_query_clauses(text: str) -> list[str]:
    raw = str(text or "").strip()
    if not raw:
        return []
    first_pass = [part.strip(" ，,、\t") for part in _SENTENCE_SPLIT_RE.split(raw)]
    clauses: list[str] = []
    for part in first_pass:
        if not part:
            continue
        subparts = [sub.strip(" ，,、\t") for sub in _TOPIC_CONNECTOR_SPLIT_RE.split(part)]
        for sub in subparts:
            clean = sub.strip()
            if len(clean) >= 4:
                clauses.append(clean)
    if len(clauses) >= 2:
        return clauses
    return [raw]


def _score_texts(scorer: object, query_text: str, candidates: Sequence[str]) -> list[float]:
    if not candidates:
        return []
    if hasattr(scorer, "score_cached"):
        return [float(v) for v in scorer.score_cached(query_text, list(candidates), persist=True)]
    if hasattr(scorer, "score_dialogue"):
        return [float(v) for v in scorer.score_dialogue(query_text, list(candidates))]
    return [float(v) for v in scorer.score(query_text, list(candidates))]


def _score_clauses(scorer: object, clauses: Sequence[str], candidates: Sequence[str]) -> list[list[float]]:
    if not clauses:
        return []
    if not candidates:
        return [[] for _ in clauses]
    if hasattr(scorer, "score_many"):
        return [
            [float(v) for v in row]
            for row in scorer.score_many(list(clauses), list(candidates), persist=True)
        ]
    return [_score_texts(scorer, clause, candidates) for clause in clauses]


def _matter_mentioned(matter: str, clause: str) -> bool:
    clean = matter.strip().casefold()
    if len(clean) < 2:
        return False
    return clean in clause.casefold()


def _chain_tail_phase(
    model: EpisodeNodeReadModel,
    chain_root: str,
    valid_nodes: Mapping[str, Mapping[str, Any]],
) -> str:
    raw_chain = model.chains_by_root.get(chain_root, ())
    for nid in reversed(raw_chain):
        node = valid_nodes.get(nid)
        if node is not None:
            return str(node.get("phase") or "").strip()
    return ""


def _record_selected(
    selected_by_root: dict[str, tuple[str, float]],
    root: str,
    nid: str,
    eff_sim: float,
) -> None:
    prev = selected_by_root.get(root)
    if prev is None or eff_sim > prev[1]:
        selected_by_root[root] = (nid, eff_sim)


def _find_companion_start_chain(
    model: EpisodeNodeReadModel,
    valid_nodes: Mapping[str, Mapping[str, Any]],
    tainted: set[str],
    *,
    clause: str,
    top_root: str,
    top_nid: str,
    query,
    scorer: object,
) -> tuple[str, str, float] | None:
    """Locate a same-actor start chain within the companion window when top_root lacks a 开始 node."""
    top_chain_ids = model.chains_by_root.get(top_root, ())
    top_valid_nodes = [
        valid_nodes[nid]
        for nid in top_chain_ids
        if nid in valid_nodes and nid not in tainted
    ]
    if any(str(node.get("phase") or "").strip() == START_PHASE for node in top_valid_nodes):
        return None
    top_node = valid_nodes.get(top_nid)
    if top_node is None:
        return None
    top_actor = str(top_node.get("actor") or "").strip()
    chain_dates = [
        str(node.get("active_date") or "").strip()
        for node in top_valid_nodes
        if str(node.get("active_date") or "").strip()
    ]
    if not top_actor or not chain_dates:
        return None
    try:
        min_chain_date = date.fromisoformat(min(chain_dates))
        date.fromisoformat(max(chain_dates))
    except ValueError:
        return None
    window_start = (min_chain_date - timedelta(days=START_COMPANION_WINDOW_DAYS)).isoformat()
    window_end = max(chain_dates)

    eligible_chains: list[tuple[str, Mapping[str, Any], list[Mapping[str, Any]]]] = []
    unique_bodies: dict[str, None] = {}
    for cand_root, raw_chain in model.chains_by_root.items():
        if cand_root == top_root or cand_root in tainted or cand_root not in valid_nodes:
            continue
        root_node = valid_nodes[cand_root]
        if str(root_node.get("phase") or "").strip() != START_PHASE:
            continue
        if str(root_node.get("actor") or "").strip() != top_actor:
            continue
        root_date = str(root_node.get("active_date") or "").strip()
        if not root_date or root_date < window_start or root_date > window_end:
            continue
        if (query.date_from and root_date < query.date_from) or (query.date_to and root_date > query.date_to):
            continue
        cand_nodes = [
            valid_nodes[nid]
            for nid in raw_chain
            if nid in valid_nodes
            and nid not in tainted
            and (not query.date_from or str(valid_nodes[nid].get("active_date") or "") >= query.date_from)
            and (not query.date_to or str(valid_nodes[nid].get("active_date") or "") <= query.date_to)
        ]
        if not cand_nodes:
            continue
        eligible_chains.append((cand_root, root_node, cand_nodes))
        for node in cand_nodes:
            unique_bodies[str(node["body"])] = None

    if not eligible_chains or not unique_bodies:
        return None
    body_list = list(unique_bodies)
    q_scores = _score_texts(scorer, clause, body_list)
    top_scores = _score_texts(scorer, str(top_node["body"]), body_list)
    q_map = dict(zip(body_list, q_scores, strict=True))
    top_map = dict(zip(body_list, top_scores, strict=True))

    best: tuple[float, float, str, str] | None = None
    for cand_root, root_node, cand_nodes in eligible_chains:
        q_root = q_map[str(root_node["body"])]
        q_chain = max(q_map[str(node["body"])] for node in cand_nodes)
        top_chain = max(top_map[str(node["body"])] for node in cand_nodes)
        if q_chain < START_COMPANION_QUERY_MIN_SIM:
            continue
        if q_root < START_COMPANION_DIRECT_QUERY_MIN_SIM and top_chain < START_COMPANION_TOPIC_MIN_SIM:
            continue
        comp_score = 0.5 * q_chain + 0.5 * top_chain
        candidate_key = (comp_score, q_root, str(root_node.get("reported_at") or ""), cand_root)
        if best is None or candidate_key > best:
            best = candidate_key

    if best is None:
        return None
    return best[3], best[3], best[0]


def choose_direct_nodes(
    model: EpisodeNodeReadModel,
    valid_nodes: Mapping[str, Mapping[str, Any]],
    tainted: set[str],
    query,
    scorer: object,
    *,
    direct_box_hits: frozenset[str] = frozenset(),
    threshold: float = DEFAULT_DIRECT_THRESHOLD,
    ambiguous_support: float | None = None,
    max_chains: int = 4,
) -> list[tuple[str, str, float]]:
    """Select directly hit verified chains without cross-chain bleed or ambiguous borderline picks."""
    if max_chains <= 0:
        return []
    candidates = [
        node
        for nid, node in valid_nodes.items()
        if nid not in tainted
        and (not query.date_from or str(node.get("active_date") or "") >= query.date_from)
        and (not query.date_to or str(node.get("active_date") or "") <= query.date_to)
    ]
    if not candidates:
        return []

    clauses = _split_query_clauses(query.text)
    if not clauses:
        return []

    bodies = [str(node["body"]) for node in candidates]
    selected_by_root: dict[str, tuple[str, float]] = {}
    all_clause_scores = _score_clauses(scorer, clauses, bodies)

    for clause, raw_scores in zip(clauses, all_clause_scores, strict=True):
        is_start_clause = bool(_START_QUERY_RE.search(clause))
        clause_threshold = (
            min(threshold, START_QUERY_DIRECT_THRESHOLD)
            if is_start_clause and threshold <= DEFAULT_DIRECT_THRESHOLD
            else threshold
        )
        chain_best: dict[str, tuple[float, float, str, bool, str]] = {}
        for node, raw_sim in zip(candidates, raw_scores):
            nid = str(node["id"])
            box_id = str(node.get("event_id") or "")
            is_box_hit = box_id in direct_box_hits
            eff_sim = raw_sim
            if is_box_hit and raw_sim >= DIRECT_BOX_MIN_SIM:
                eff_sim = min(1.0, raw_sim + DIRECT_BOX_BOOST)
            if ambiguous_support is not None and not is_box_hit:
                if eff_sim < ambiguous_support + AMBIGUOUS_MARGIN:
                    continue
            root = model.root_by_node[nid]
            matter = str(node.get("matter") or "")
            prev = chain_best.get(root)
            if prev is None or eff_sim > prev[0] or (eff_sim == prev[0] and raw_sim > prev[1]):
                chain_best[root] = (eff_sim, raw_sim, nid, is_box_hit, matter)

        passing = [
            (root, *vals)
            for root, vals in chain_best.items()
            if vals[0] >= clause_threshold
        ]
        if not passing:
            continue
        passing.sort(key=lambda item: (-item[1], -item[2], item[0]))
        top_root, top_eff, _top_raw, top_nid, top_box_hit, top_matter = passing[0]
        top_box = str(valid_nodes[top_nid].get("event_id") or "")
        if len(passing) >= 2:
            sec_root, sec_eff, _, sec_nid, sec_box_hit, sec_matter = passing[1]
            sec_box = str(valid_nodes[sec_nid].get("event_id") or "")
            same_box = bool(top_box and top_box == sec_box)
            # Hold conservatively only when two different-box chains nearly tie near threshold.
            if (
                not same_box
                and top_eff < clause_threshold + AMBIGUOUS_MARGIN
                and (top_eff - sec_eff) < AMBIGUOUS_MARGIN
                and not (top_box_hit and not sec_box_hit)
                and not (_matter_mentioned(top_matter, clause) and not _matter_mentioned(sec_matter, clause))
            ):
                continue

        _record_selected(selected_by_root, top_root, top_nid, top_eff)
        if is_start_clause:
            companion = _find_companion_start_chain(
                model,
                valid_nodes,
                tainted,
                clause=clause,
                top_root=top_root,
                top_nid=top_nid,
                query=query,
                scorer=scorer,
            )
            if companion is not None:
                comp_root, comp_nid, comp_score = companion
                _record_selected(selected_by_root, comp_root, comp_nid, max(top_eff + 1e-4, comp_score))
        if len(passing) >= 2:
            sec_root, sec_eff, _, sec_nid, _sec_box_hit, _sec_matter = passing[1]
            sec_box = str(valid_nodes[sec_nid].get("event_id") or "")
            if (top_box and top_box == sec_box and sec_eff >= clause_threshold) or (
                _chain_tail_phase(model, top_root, valid_nodes) in OUTCOME_PHASES
                and sec_eff >= max(clause_threshold, top_eff - 0.08)
            ):
                _record_selected(selected_by_root, sec_root, sec_nid, sec_eff)

    ordered = sorted(
        ((root, nid, score) for root, (nid, score) in selected_by_root.items()),
        key=lambda item: (-item[2], item[0]),
    )
    return ordered[:max_chains]


_WS_JSON_KEY_RE = re.compile(
    r'^\s*(?:\{|\[工作坊客观事件；|来访与工单进度分别记录\]|'
    r'"(?:kind|title|timestamp|job_id|receipt_id|revision|summary|reason|brief|plan|actions|'
    r'tokens|token_cap|budget_summary|source|invitation_message_id|artifacts|reply_timing|action|visibility)"\s*:)'
)
_WS_PROSE_START_RE = re.compile(
    r'^\s*(?:K\s*当时|K\s*本次|你当时|你本次|\[20\d{2}|-\s+|•\s+|K来访时|人类伙伴(?:说|问|在|看|给)|当时工作坊|看过作品目录)'
)


_COMPACT_KIND_LABELS = {
    "visit_started": "开始来访",
    "visit_finished": "来访结束",
    "visit_failed": "来访中断",
    "visit_interrupted": "来访中断",
    "accepted": "已接单",
    "plan": "收到方案",
    "confirmed": "确认工单",
    "modified": "补充需求",
    "inspiration_added": "补充灵感",
    "decision_required": "待回答问题",
    "decision_answered": "已回复问题",
    "ready": "成品待验收",
    "accepted_work": "已验收",
    "artifact_shared": "提交成品",
    "published": "公开作品",
    "cabinet_visited": "看了作品柜",
    "budget_paused": "额度不足暂停",
    "quality_blocked": "质检暂停等待",
    "failed": "制作失败",
    "recovery_required": "等待处理卡点",
    "resource_approval": "批准延长工作",
}

_COMPACT_REASON_MAP = {
    "calibration_required": "等待额度校准",
    "calibration_reset": "额度窗口已重置，待重新校准",
    "calibration_unavailable": "暂无法核对剩余额度",
}

_COMPACT_BOILERPLATE_RES = (
    re.compile(r"；现在可查看讨论、作品并补充灵感。?"),
    re.compile(r"。?浏览记录不代表验收或喜欢。?"),
    re.compile(r"；?工单与现场保留。?"),
    re.compile(r"；?实际动作按原记录保留。?"),
    re.compile(r"；原方案保留在历史，新一轮方案由\s*[K你]\s*确认。?"),
    re.compile(r"，原验收作品保留，新方案仍由\s*[K你]\s*确认。?"),
    re.compile(r"；按现有确认和开工条件继续，扩大范围仍重新讨论方案。?"),
    re.compile(r"；原方案确认保留，回答后按开工条件继续。?"),
    re.compile(r"\s*方案确认保留，停止重复邀请，修复执行卡点后再恢复。?"),
    re.compile(r"；(?:空闲后|条件恢复后)自动续跑(?:，不追加额度)?。?"),
    re.compile(r"；样本不足不强停正常交付，不额外空跑。?"),
)


def _clean_compact_detail(kind: str, detail: str) -> str:
    text = str(detail or "").strip()
    if not text:
        return ""
    if text in _COMPACT_REASON_MAP:
        return _COMPACT_REASON_MAP[text]
    if text in {
        "这次工作坊合作已完成。",
        "这次工作坊来访已结束。",
        "这次工作坊来访已结束；实际动作按原记录保留。",
    }:
        return ""
    if text == "人类伙伴的快捷邀请已保存，K 正在来访工作坊。":
        return "收到人类伙伴邀请，正在去工作坊"
    text = text.replace("K 完成这次工作坊来访：", "")
    text = text.replace("本次短等因超时或排队结束，进展留待后续来访。", "（短等超时，进展待下次继续）")
    for pat in _COMPACT_BOILERPLATE_RES:
        text = pat.sub("", text)
    if kind == "cabinet_visited":
        text = re.sub(r"^人类伙伴来参观作品柜了，这是第\s*(\d+)\s*次；参观时间\s*", r"第 \1 次，", text)
    text = re.sub(r"\s+", " ", text).strip(" ；，")
    if text and text.endswith(("：", "，")):
        text = text.rstrip("：，")
    return text


def _format_workshop_json_chunk(chunk_lines: Sequence[str]) -> str:
    """Turn a raw or truncated workshop JSON fragment into a concise Chinese summary."""

    joined = "".join(line.strip() for line in chunk_lines)
    joined = joined.replace("[工作坊客观事件；来访与工单进度分别记录]", "").replace("来访与工单进度分别记录]", "").strip()
    m_kind = re.search(r'"kind"\s*:\s*"([^"]*)"', joined)
    kind = m_kind.group(1).strip() if m_kind else ""
    m_title = re.search(r'"title"\s*:\s*"([^"]*)"', joined)
    title = m_title.group(1).strip() if m_title else ""
    if title == "K 的保密工单":
        title = "你的保密工单"

    details: list[str] = []
    for raw_val in [*re.findall(r'"summary"\s*:\s*"([^"]*)', joined), *re.findall(r'"reason"\s*:\s*"([^"]*)', joined)]:
        cleaned = _clean_compact_detail(kind, raw_val.strip())
        if not cleaned or cleaned in ("保密工单有进展，内容尚未公开。", "K 的保密工单有进展；正文、讨论与作品暂未公开。"):
            continue
        cleaned = re.sub(r"^这次工作坊", "", cleaned).strip()
        if cleaned and cleaned not in details:
            details.append(cleaned)

    names = [
        n.strip()
        for n in re.findall(r'"name"\s*:\s*"([^"]*)"', joined)
        if n.strip() and n.strip() not in details
    ]

    if not kind and not title and not details and not names:
        return ""

    head = ""
    if title and kind:
        label = _COMPACT_KIND_LABELS.get(kind, kind)
        if kind in ("visit_started", "visit_finished", "visit_failed", "visit_interrupted") and title in ("K 的工作坊来访", "你的工作坊来访", "工作坊来访", ""):
            head = "工作坊来访结束" if kind == "visit_finished" else f"工作坊{label}"
        else:
            head = f"「{title}」· {label}"
    elif title:
        head = f"「{title}」"
    elif kind:
        head = _COMPACT_KIND_LABELS.get(kind, kind)

    parts = [head] if head else []
    if details:
        parts.append("；".join(details))
    text = "：".join(parts) if parts else ""
    if names:
        art_note = "成品：" + "、".join(names[:4])
        text = f"{text}（{art_note}）" if text else art_note
    return text


def _humanize_workshop_verified_text(vtext: str) -> str:
    """Clean raw frozen workshop JSON fragments at recall read time without mutating stored rows."""
    if not vtext:
        return vtext
    has_marker = (
        "[工作坊客观事件；" in vtext
        or "来访与工单进度分别记录]" in vtext
        or ('"kind":' in vtext and any(t in vtext for t in ('"K 的保密工单"', '"job_id"', '"K 的工作坊来访"')))
        or ('"summary": "这次工作坊' in vtext)
    )
    if not has_marker:
        return vtext

    output: list[str] = []
    chunk: list[str] = []

    def _flush() -> None:
        if not chunk:
            return
        rendered = _format_workshop_json_chunk(chunk)
        if rendered and rendered not in output:
            output.append(rendered)
        chunk.clear()

    for line in vtext.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if _WS_JSON_KEY_RE.match(stripped) or (
            chunk and not _WS_PROSE_START_RE.match(stripped) and (
                '":' in stripped
                or stripped in ("}", "]", "},", "],")
                or stripped.endswith(('"', '",', '}', '}]', '"}'))
                or re.match(r'^[\u4e00-\u9fffA-Za-z0-9_，。；：、（）《》\s]{1,24}$', stripped)
                and any(tok in "".join(chunk[-2:]) for tok in ('"summary":', '"reason":', '"kind":', '"title":', '来访与工单进度'))
                and not stripped.startswith(("K", "你", "人类伙伴"))
            )
        ):
            chunk.append(stripped)
            if stripped.endswith("}") and "actions" not in stripped:
                _flush()
            continue
        _flush()
        output.append(stripped)
    _flush()
    return "\n".join(output) if output else vtext


_ACTOR_LABELS = {
    "human": "人类伙伴",
    "k": "K",
    "other": "他人",
}


def _actor_label(actor: str) -> str:
    clean = str(actor or "").strip()
    return _ACTOR_LABELS.get(clean, clean or "未知")


def _with_chain_header(nodes: Sequence[Mapping[str, Any]], body: str) -> str:
    if not body:
        return ""
    actors = list(dict.fromkeys(_actor_label(str(node.get("actor") or "").strip()) for node in nodes))
    actor_text = "/".join(actors) if actors else "未知"
    return f"【事件链 · 主体：{actor_text}】\n{body}"


def _format_node_block(node: Mapping[str, Any], *, seen_spans: set[tuple[str, int, int]]) -> tuple[str, tuple[tuple[str, int, int], ...]]:
    active_date = str(node.get("active_date") or "")
    phase = str(node.get("phase") or "").strip()
    matter = str(node.get("matter") or "").strip()
    header = f"[{active_date} | {phase}] {matter}" if phase else f"[{active_date}] {matter}"
    vtext = _humanize_workshop_verified_text(str(node.get("verified_text") or "").strip())
    anchors = node.get("anchors") or ()
    node_spans = tuple(
        (str(a["message_id"]), int(a["span_start"]), int(a["span_end"]))
        for a in anchors
        if a.get("message_id")
    )
    if vtext and node_spans and set(node_spans).issubset(seen_spans):
        return header, node_spans
    text = f"{header}\n{vtext}" if vtext else header
    return text, node_spans


def _render_chain_subset(
    node_list: Sequence[Mapping[str, Any]],
    *,
    seen_spans: set[tuple[str, int, int]],
) -> tuple[str, tuple[tuple[str, int, int], ...]]:
    parts: list[str] = []
    spans: list[tuple[str, int, int]] = []
    local_seen = set(seen_spans)
    for node in node_list:
        block, node_spans = _format_node_block(node, seen_spans=local_seen)
        if block not in parts:
            parts.append(block)
        spans.extend(node_spans)
        local_seen.update(node_spans)
    return "\n".join(parts), tuple(dict.fromkeys(spans))


def _node_spans(node: Mapping[str, Any], *, direct_only: bool = False) -> tuple[tuple[str, int, int], ...]:
    return tuple(
        (str(a["message_id"]), int(a["span_start"]), int(a["span_end"]))
        for a in (node.get("anchors") or ())
        if a.get("message_id") and (not direct_only or a.get("direct"))
    )


def _index_shared_span_corrections(
    valid_nodes: Mapping[str, Mapping[str, Any]],
) -> dict[tuple[str, int, int], list[Mapping[str, Any]]]:
    by_span: dict[tuple[str, int, int], list[Mapping[str, Any]]] = defaultdict(list)
    for node in valid_nodes.values():
        if str(node.get("phase") or "").strip() != "更正":
            continue
        for span in dict.fromkeys(_node_spans(node, direct_only=False)):
            by_span[span].append(node)
    return by_span


def _collect_shared_span_corrections(
    node: Mapping[str, Any],
    *,
    existing_ids: set[str],
    corrections_by_span: Mapping[tuple[str, int, int], Sequence[Mapping[str, Any]]],
) -> list[Mapping[str, Any]]:
    node_time = instant(str(node.get("reported_at") or ""))
    actor = str(node.get("actor") or "")
    matched: dict[str, Mapping[str, Any]] = {}
    for span in _node_spans(node, direct_only=True):
        for cand in corrections_by_span.get(span, ()):
            cid = str(cand["id"])
            if cid in existing_ids or cid in matched:
                continue
            if str(cand.get("actor") or "") != actor:
                continue
            if instant(str(cand.get("reported_at") or "")) <= node_time:
                continue
            matched[cid] = cand
    return sorted(matched.values(), key=lambda c: (instant(str(c["reported_at"])), str(c["id"])))


def _collect_same_box_replacements(
    node: Mapping[str, Any],
    *,
    model: EpisodeNodeReadModel,
    valid_nodes: Mapping[str, Mapping[str, Any]],
    invalid_in_cutoff: set[str],
    existing_ids: set[str],
    rendered_node_ids: set[str],
    query_text: str,
    scorer: object | None,
) -> list[Mapping[str, Any]]:
    if str(node.get("phase") or "").strip() != "取消":
        return []
    box_id = str(node.get("event_id") or "")
    if not box_id:
        return []
    sib_ids = [
        nid
        for nid in model.nodes_by_box.get(box_id, ())
        if nid in valid_nodes
        and nid not in existing_ids
        and nid not in rendered_node_ids
        and str(valid_nodes[nid].get("phase") or "").strip() in _SIBLING_REPLACEMENT_PHASES
    ]
    if not sib_ids or scorer is None:
        return []
    sib_nodes = [valid_nodes[nid] for nid in sib_ids]
    sib_bodies = [str(s["body"]) for s in sib_nodes]
    sib_matters = [str(s.get("matter") or s["body"]) for s in sib_nodes]
    q_scores = _score_texts(scorer, query_text, sib_bodies) if query_text else [0.0 for _ in sib_nodes]
    node_matter = str(node.get("matter") or "").strip()
    m_scores = _score_texts(scorer, node_matter, sib_matters) if node_matter else [0.0 for _ in sib_nodes]
    relevant = [
        sib
        for sib, qs, ms in zip(sib_nodes, q_scores, m_scores)
        if qs >= SIBLING_QUERY_MIN_SIM or ms >= SIBLING_MATTER_MIN_SIM
    ]
    expanded: list[Mapping[str, Any]] = []
    seen = set(existing_ids) | set(rendered_node_ids)
    for sib in sorted(relevant, key=lambda c: (instant(str(c["reported_at"])), str(c["id"]))):
        sid = str(sib["id"])
        sib_root = model.root_by_node.get(sid, sid)
        raw_sib_chain = model.chains_by_root.get(sib_root, (sid,))
        s_idx = raw_sib_chain.index(sid) if sid in raw_sib_chain else 0
        if any(
            nid in invalid_in_cutoff and str(model.nodes_by_id[nid].get("phase") or "") in OUTCOME_PHASES
            for nid in raw_sib_chain[s_idx + 1 :]
        ):
            continue
        for member_id in raw_sib_chain[s_idx:]:
            if member_id in valid_nodes and member_id not in seen:
                expanded.append(valid_nodes[member_id])
                seen.add(member_id)
    return expanded


def render_node_chains(
    model: EpisodeNodeReadModel,
    selected_chains: Sequence[tuple[str, str, float]],
    valid_nodes: Mapping[str, Mapping[str, Any]],
    invalid_in_cutoff: set[str],
    *,
    budget: int,
    query_text: str = "",
    scorer: object | None = None,
    require_multi_node: bool = False,
) -> EpisodeNodeSelection:
    """Expand verified chains with start/correction/replacement preservation and node-aware box dedup."""
    if budget <= 0 or not selected_chains:
        return EpisodeNodeSelection(materials=(), selected_roots=(), covered_boxes=frozenset())

    materials: list[Material] = []
    selected_roots: list[str] = []
    candidate_covered_boxes: set[str] = set()
    rendered_node_ids: set[str] = set()
    used_chars = 0
    seen_spans: set[tuple[str, int, int]] = set()
    asks_start = bool(query_text and _START_QUERY_RE.search(query_text))
    corrections_by_span = _index_shared_span_corrections(valid_nodes)

    for chain_root, hit_nid, _score in selected_chains:
        raw_chain = model.chains_by_root.get(chain_root, ())
        if not raw_chain:
            continue
        hit_idx = raw_chain.index(hit_nid) if hit_nid in raw_chain else 0
        # Double-check outcome guard at chain level before rendering.
        if any(
            nid in invalid_in_cutoff and str(model.nodes_by_id[nid].get("phase") or "") in OUTCOME_PHASES
            for nid in raw_chain[hit_idx + 1 :]
        ):
            continue

        valid_chain = [valid_nodes[nid] for nid in raw_chain if nid in valid_nodes]
        if not valid_chain or hit_nid not in valid_nodes:
            continue

        mandatory_ids: set[str] = {hit_nid}
        latest_valid_id = str(valid_chain[-1]["id"])
        if latest_valid_id != hit_nid:
            mandatory_ids.add(latest_valid_id)
        if asks_start:
            mandatory_ids.add(str(valid_chain[0]["id"]))
            for node in valid_chain:
                if str(node.get("phase") or "").strip() == "开始":
                    mandatory_ids.add(str(node["id"]))
                    break
        for node in valid_chain:
            nid = str(node["id"])
            if raw_chain.index(nid) > hit_idx and str(node.get("phase") or "") in OUTCOME_PHASES:
                mandatory_ids.add(nid)

        existing_ids = {str(n["id"]) for n in valid_chain}
        expanded_chain: list[Mapping[str, Any]] = []
        for node in valid_chain:
            nid = str(node["id"])
            if nid not in {str(x["id"]) for x in expanded_chain}:
                expanded_chain.append(node)
            for corr in _collect_shared_span_corrections(
                node, existing_ids=existing_ids | {str(x["id"]) for x in expanded_chain}, corrections_by_span=corrections_by_span
            ):
                expanded_chain.append(corr)
                mandatory_ids.add(str(corr["id"]))
                existing_ids.add(str(corr["id"]))
            for sib in _collect_same_box_replacements(
                node,
                model=model,
                valid_nodes=valid_nodes,
                invalid_in_cutoff=invalid_in_cutoff,
                existing_ids=existing_ids | {str(x["id"]) for x in expanded_chain},
                rendered_node_ids=rendered_node_ids,
                query_text=query_text,
                scorer=scorer,
            ):
                expanded_chain.append(sib)
                mandatory_ids.add(str(sib["id"]))
                existing_ids.add(str(sib["id"]))

        if require_multi_node and len(expanded_chain) < 2:
            continue

        mandatory_nodes = [node for node in expanded_chain if str(node["id"]) in mandatory_ids]
        full_body, full_spans = _render_chain_subset(expanded_chain, seen_spans=seen_spans)
        mand_body, mand_spans = _render_chain_subset(mandatory_nodes, seen_spans=seen_spans)
        full_text = _with_chain_header(expanded_chain, full_body)
        mand_text = _with_chain_header(mandatory_nodes, mand_body)

        separator = 2 if materials else 0
        if used_chars + separator + len(full_text) <= budget:
            chosen_nodes = expanded_chain
            chosen_text = full_text
            chosen_spans = full_spans
        elif used_chars + separator + len(mand_text) <= budget:
            chosen_nodes = mandatory_nodes
            chosen_text = mand_text
            chosen_spans = mand_spans
        else:
            # Never truncate away a mandatory outcome leaving an isolated older plan.
            continue

        chain_mids = tuple(
            dict.fromkeys(mid for node in chosen_nodes for mid in node.get("message_ids") or ())
        )
        chain_box_ids = tuple(
            dict.fromkeys(str(node["event_id"]) for node in expanded_chain if node.get("event_id"))
        )
        materials.append(
            Material(
                layer="episode_node",
                key=f"chain:{chain_root}",
                text=chosen_text,
                message_ids=chain_mids,
                event_ids=chain_box_ids,
            )
        )
        selected_roots.append(chain_root)
        rendered_node_ids.update(str(node["id"]) for node in chosen_nodes)
        candidate_covered_boxes.update(chain_box_ids)
        for legacy_id in model.overlap_by_chain.get(chain_root, ()):
            candidate_covered_boxes.update(
                overlay_box_chain(
                    legacy_id,
                    model.old_paths,
                    model.chains_by_root,
                    model.nodes_by_id,
                    model.confirmed_overlap,
                    enabled=True,
                )
            )
        seen_spans.update(chosen_spans)
        used_chars += separator + len(chosen_text)

    covered_boxes: set[str] = set()
    for box_id in candidate_covered_boxes:
        unrendered_sibs = [
            valid_nodes[nid]
            for nid in model.nodes_by_box.get(box_id, ())
            if nid in valid_nodes and nid not in rendered_node_ids
        ]
        if not unrendered_sibs:
            covered_boxes.add(box_id)
            continue
        if query_text and scorer is not None:
            sib_scores = _score_texts(scorer, query_text, [str(s["body"]) for s in unrendered_sibs])
            if all(sim < SIBLING_QUERY_MIN_SIM for sim in sib_scores):
                covered_boxes.add(box_id)
        else:
            covered_boxes.add(box_id)

    return EpisodeNodeSelection(
        materials=tuple(materials),
        selected_roots=tuple(selected_roots),
        covered_boxes=frozenset(covered_boxes),
    )


def _frequency_label_matched(item: Material, query_text: str) -> bool:
    if item.layer != "frequency":
        return False
    behavior = str(item.key or "").rsplit("/", 1)[-1].strip()
    return bool(behavior and behavior in query_text)


def _filter_projection_and_materials(
    execution,
    visible_rendered: set[tuple[str, str]],
    covered_boxes: frozenset[str],
    materials: Sequence[Material],
    *,
    drop_unmatched_frequency: bool,
    query_text: str,
    episode_policy: RecallContextPolicy,
    full_policy: RecallContextPolicy,
    sources_only: bool = False,
    max_unanchored_events: int | None = None,
) -> tuple[RecallContextProjection, list[Material]]:
    kept_hits_list = []
    unanchored_events = 0
    for hit in execution.result.hits:
        if (hit.document.source_layer, hit.document.document_id) not in visible_rendered:
            continue
        if hit.document.event_ids and set(hit.document.event_ids).issubset(covered_boxes):
            continue
        if (
            max_unanchored_events is not None
            and hit.document.source_layer == "event"
            and not hit.direct_match
            and not hit.contextual_reason
        ):
            if unanchored_events >= max_unanchored_events:
                continue
            unanchored_events += 1
        kept_hits_list.append(hit)
    kept_hits = tuple(kept_hits_list)
    updated_proj = build_recall_context(
        replace(execution.result, hits=kept_hits),
        execution.evidence,
        policy=episode_policy,
        sources_only=sources_only,
    )
    updated_proj = replace(updated_proj, hard_char_limit=full_policy.max_total_chars)
    remaining_materials: list[Material] = []
    for item in materials:
        if drop_unmatched_frequency and item.layer == "frequency" and not _frequency_label_matched(item, query_text):
            continue
        if item.layer == "event" and item.event_ids and set(item.event_ids).issubset(covered_boxes):
            continue
        remaining_materials.append(item)
    return updated_proj, remaining_materials


def _preselect_candidate_node_ids(
    model: EpisodeNodeReadModel,
    query,
    scorer: object,
    *,
    direct_box_hits: frozenset[str],
    threshold: float,
    before: datetime,
    today: str,
    excluded: set[str],
    exclude_active_dates: Sequence[str],
) -> set[str]:
    """Identify candidate chain nodes using prewarmed bodies before live source verification."""
    excluded_dates = set(exclude_active_dates)
    clauses = _split_query_clauses(query.text)
    if not clauses:
        return set()
    prewarmed = model.prewarmed_bodies
    candidates: list[dict[str, Any]] = []
    for nid, node in model.nodes_by_id.items():
        body = prewarmed.get(nid)
        if not body:
            continue
        active_date = str(node.get("active_date") or "")
        if not active_date or active_date >= today or active_date in excluded_dates:
            continue
        if (query.date_from and active_date < query.date_from) or (query.date_to and active_date > query.date_to):
            continue
        reported_at = str(node.get("reported_at") or "")
        if not reported_at or instant(reported_at) > before:
            continue
        anchors = node.get("anchors") or ()
        if not anchors or any(str(a.get("message_id") or "") in excluded for a in anchors):
            continue
        candidates.append(node)
    if not candidates:
        return set()

    bodies = [prewarmed[str(node["id"])] for node in candidates]
    all_scores = _score_clauses(scorer, clauses, bodies)
    sim_floor = min(0.42, threshold - 0.12)
    candidate_roots: set[str] = set()
    start_anchor_chains: list[tuple[str, float]] = []

    for clause, raw_scores in zip(clauses, all_scores, strict=True):
        chain_best: dict[str, float] = {}
        for node, raw_sim in zip(candidates, raw_scores, strict=True):
            nid = str(node["id"])
            root = model.root_by_node.get(nid, nid)
            box_id = str(node.get("event_id") or "")
            if box_id in direct_box_hits:
                candidate_roots.add(root)
            if raw_sim >= sim_floor:
                candidate_roots.add(root)
            prev = chain_best.get(root)
            if prev is None or raw_sim > prev:
                chain_best[root] = raw_sim
        top_roots = sorted(chain_best.items(), key=lambda kv: -kv[1])[:24]
        for root, _score in top_roots:
            candidate_roots.add(root)
        if _START_QUERY_RE.search(clause):
            start_anchor_chains.extend(top_roots[:5])

    # Include companion start chains within +/- window when any clause asks when it started.
    for top_root, _score in start_anchor_chains:
        top_chain = model.chains_by_root.get(top_root, (top_root,))
        actors = {
            str(model.nodes_by_id[nid].get("actor") or "").strip()
            for nid in top_chain
            if nid in model.nodes_by_id
        } - {""}
        dates = [
            str(model.nodes_by_id[nid].get("active_date") or "").strip()
            for nid in top_chain
            if nid in model.nodes_by_id and str(model.nodes_by_id[nid].get("active_date") or "").strip()
        ]
        if not actors or not dates:
            continue
        try:
            win_start = (date.fromisoformat(min(dates)) - timedelta(days=START_COMPANION_WINDOW_DAYS)).isoformat()
            win_end = max(dates)
        except ValueError:
            continue
        for cand_root, cand_chain in model.chains_by_root.items():
            root_node = model.nodes_by_id.get(cand_root)
            if root_node is None:
                continue
            if str(root_node.get("phase") or "").strip() != START_PHASE:
                continue
            if str(root_node.get("actor") or "").strip() not in actors:
                continue
            rdate = str(root_node.get("active_date") or "").strip()
            if rdate and win_start <= rdate <= win_end:
                candidate_roots.add(cand_root)

    if not candidate_roots:
        return set()

    # Expand 1 hop across same-box siblings and shared-span corrections, and ALWAYS include whole chains.
    span_index: dict[tuple[str, int, int], list[str]] = defaultdict(list)
    if model.prewarmed_spans:
        for nid, spans in model.prewarmed_spans.items():
            node = model.nodes_by_id.get(nid)
            if node and str(node.get("phase") or "").strip() == "更正":
                root = model.root_by_node.get(nid, nid)
                for span in spans:
                    span_index[span].append(root)

    expanded_roots = set(candidate_roots)
    for root in list(candidate_roots):
        for nid in model.chains_by_root.get(root, (root,)):
            node = model.nodes_by_id.get(nid)
            if node is None:
                continue
            box_id = str(node.get("event_id") or "")
            if box_id:
                for sib_nid in model.nodes_by_box.get(box_id, ()):
                    expanded_roots.add(model.root_by_node.get(sib_nid, sib_nid))
            for span in model.prewarmed_spans.get(nid, ()):
                for corr_root in span_index.get(span, ()):
                    expanded_roots.add(corr_root)

    return {
        member_id
        for root in expanded_roots
        for member_id in model.chains_by_root.get(root, (root,))
    }


def apply_episode_node_overlay(
    service,
    query,
    execution,
    projection: RecallContextProjection,
    *,
    anchor,
    reference_date,
    full_policy: RecallContextPolicy,
    episode_policy: RecallContextPolicy,
    lanes: tuple[str, ...],
    materials: Sequence[Material],
    before: datetime,
    today: str,
    excluded: set[str],
    event_fallback: set[str] | frozenset[str] = frozenset(),
    ambiguous_support: float | None = None,
    limit: int = 4,
    automatic: bool = True,
) -> tuple[RecallContextProjection, list[Material], tuple[str, ...]]:
    """Overlay verified episode-node chains without breaking zero-node fast path or legacy recall."""
    del reference_date
    material_list = list(materials)
    if not episode_node_recall_enabled():
        return projection, material_list, lanes
    scorer = getattr(service, "semantic_index", None)
    if scorer is None:
        return projection, material_list, lanes

    is_frequency_probe = (
        automatic
        and lanes == ("frequency",)
        and not any(_frequency_label_matched(item, query.text) for item in material_list)
    )
    eligible = (
        (not automatic)
        or bool(set(lanes).intersection(ELIGIBLE_EPISODE_LANES))
        or bool(event_fallback)
        or is_frequency_probe
    )
    if not eligible:
        return projection, material_list, lanes

    model = load_episode_node_read_model(service)
    if not model.has_nodes:
        return projection, material_list, lanes

    visible_rendered = set(projection.rendered_documents)
    direct_box_hits = frozenset(
        str(eid)
        for hit in execution.result.hits
        if (hit.document.source_layer, hit.document.document_id) in visible_rendered
        and hit.document.source_layer == "event"
        and (hit.direct_match or hit.contextual_reason == "matching_box_passage")
        for eid in hit.document.event_ids
        if eid
    )
    threshold = FREQUENCY_FALLBACK_THRESHOLD if is_frequency_probe else DEFAULT_DIRECT_THRESHOLD
    candidate_node_ids: set[str] | None = None
    if model.prewarmed_bodies and len(model.nodes_by_id) > 100:
        candidate_node_ids = _preselect_candidate_node_ids(
            model,
            query,
            scorer,
            direct_box_hits=direct_box_hits,
            threshold=threshold,
            before=before,
            today=today,
            excluded=excluded,
            exclude_active_dates=getattr(query, "exclude_active_dates", ()),
        )
        if not candidate_node_ids:
            return projection, material_list, lanes

    valid_nodes, invalid_in_cutoff, tainted = _verify_turn_nodes(
        service,
        model,
        before=before,
        today=today,
        excluded=excluded,
        exclude_active_dates=getattr(query, "exclude_active_dates", ()),
        anchor=anchor,
        candidate_node_ids=candidate_node_ids,
    )
    if not valid_nodes:
        return projection, material_list, lanes

    max_chains = max(1, min(int(limit), full_policy.max_hits))
    selected = choose_direct_nodes(
        model,
        valid_nodes,
        tainted,
        query,
        scorer,
        direct_box_hits=direct_box_hits,
        threshold=threshold,
        ambiguous_support=ambiguous_support,
        max_chains=max_chains,
    )
    if not selected:
        return projection, material_list, lanes

    require_multi_node = bool(automatic and not (set(lanes) & {"outcome", "episode_count"}))
    kept_material_chars = sum(
        len(item.text) + 2
        for item in material_list
        if not (is_frequency_probe and item.layer == "frequency" and not _frequency_label_matched(item, query.text))
    )
    initial_budget = max(0, full_policy.max_total_chars - kept_material_chars)
    selection = render_node_chains(
        model,
        selected,
        valid_nodes,
        invalid_in_cutoff,
        budget=initial_budget,
        query_text=query.text,
        scorer=scorer,
        require_multi_node=require_multi_node,
    )
    if not selection.materials:
        return projection, material_list, lanes

    sources_only = bool(automatic and lanes == ("original",) and "original" in event_fallback)
    unanchored_cap = (
        MAX_UNANCHORED_EVENTS_WITH_NODE_HIT
        if automatic and lanes == ("event",)
        else None
    )
    updated_proj, remaining_materials = _filter_projection_and_materials(
        execution,
        visible_rendered,
        selection.covered_boxes,
        material_list,
        drop_unmatched_frequency=is_frequency_probe,
        query_text=query.text,
        episode_policy=episode_policy,
        full_policy=full_policy,
        sources_only=sources_only,
        max_unanchored_events=unanchored_cap,
    )

    used_existing = (len(updated_proj.text) + 2 if updated_proj.text else 0) + sum(
        len(item.text) + 2 for item in remaining_materials
    )
    actual_budget = max(0, full_policy.max_total_chars - used_existing)
    if sum(len(item.text) for item in selection.materials) + max(0, len(selection.materials) - 1) * 2 > actual_budget:
        selection = render_node_chains(
            model,
            selected,
            valid_nodes,
            invalid_in_cutoff,
            budget=actual_budget,
            query_text=query.text,
            scorer=scorer,
            require_multi_node=require_multi_node,
        )
        if not selection.materials:
            return projection, material_list, lanes
        updated_proj, remaining_materials = _filter_projection_and_materials(
            execution,
            visible_rendered,
            selection.covered_boxes,
            material_list,
            drop_unmatched_frequency=is_frequency_probe,
            query_text=query.text,
            episode_policy=episode_policy,
            full_policy=full_policy,
            sources_only=sources_only,
            max_unanchored_events=unanchored_cap,
        )

    return updated_proj, [*selection.materials, *remaining_materials], lanes
