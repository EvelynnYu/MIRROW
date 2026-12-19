"""Read-only Schema v17 episode-node chain recall with per-node source verification."""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime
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

DEFAULT_DIRECT_THRESHOLD = 0.55
FREQUENCY_FALLBACK_THRESHOLD = 0.58
DIRECT_BOX_MIN_SIM = 0.45
DIRECT_BOX_BOOST = 0.08
AMBIGUOUS_MARGIN = 0.025

ELIGIBLE_EPISODE_LANES = frozenset({"event", "outcome", "detail", "dated_event", "episode_count"})

_SENTENCE_SPLIT_RE = re.compile(r"[？?！!。；;\n]+")
_TOPIC_CONNECTOR_SPLIT_RE = re.compile(
    r"[，,]\s*(?=(?:另外|顺便|还有|对了|话说)(?:\s|[，,]|[^，,？?！!。；;\n]{2,}))"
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

    if not nodes_by_id:
        model = _EMPTY_READ_MODEL
        service._episode_node_read_cache = (key, model)
        return model

    # Populate node descriptions from verified source text when available for Rule-2 overlap checks.
    all_mids = [
        str(anchor["message_id"])
        for node in nodes_by_id.values()
        for anchor in node.get("anchors") or ()
        if anchor.get("message_id")
    ]
    messages_by_id = _fetch_messages_by_ids(service, all_mids) if all_mids else {}
    overlap_nodes: dict[str, dict[str, Any]] = {}
    prewarm_bodies: list[str] = []
    for nid, node in nodes_by_id.items():
        enriched = dict(node)
        anchors = node.get("anchors") or ()
        if messages_by_id and verify_node_sources(anchors, messages_by_id):
            vtext = _render_verified_text(anchors, messages_by_id)
            enriched["verified_text"] = vtext
            if vtext:
                prewarm_bodies.append(_node_body(node, vtext))
        overlap_nodes[nid] = enriched

    scorer = getattr(service, "semantic_index", None)
    if prewarm_bodies and hasattr(scorer, "prewarm_texts"):
        scorer.prewarm_texts(prewarm_bodies, persist=True)

    old_paths = {tid: tuple(eids) for tid, eids in old_paths_list.items()}
    nodes_by_box = {bid: tuple(nids) for bid, nids in nodes_by_box_list.items()}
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
) -> tuple[dict[str, dict[str, Any]], set[str], set[str]]:
    """Verify node sources against live authority messages and propagate outcome-loss taints."""
    excluded_dates = set(exclude_active_dates)
    anchor_ts = instant(anchor.timestamp) if anchor is not None and getattr(anchor, "timestamp", "") else None

    in_cutoff_ids: list[str] = []
    needed_mids: list[str] = []
    for nid, node in model.nodes_by_id.items():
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
        vtext = _render_verified_text(anchors, messages_by_id)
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
            if vals[0] >= threshold
        ]
        if not passing:
            continue
        passing.sort(key=lambda item: (-item[1], -item[2], item[0]))
        top_root, top_eff, _top_raw, top_nid, top_box_hit, top_matter = passing[0]
        if len(passing) >= 2:
            _sec_root, sec_eff, _, _, sec_box_hit, sec_matter = passing[1]
            # Hold conservatively only when two competing chains nearly tie near threshold.
            if (
                top_eff < threshold + AMBIGUOUS_MARGIN
                and (top_eff - sec_eff) < AMBIGUOUS_MARGIN
                and not (top_box_hit and not sec_box_hit)
                and not (_matter_mentioned(top_matter, clause) and not _matter_mentioned(sec_matter, clause))
            ):
                continue

        prev_selected = selected_by_root.get(top_root)
        if prev_selected is None or top_eff > prev_selected[1]:
            selected_by_root[top_root] = (top_nid, top_eff)

    ordered = sorted(
        ((root, nid, score) for root, (nid, score) in selected_by_root.items()),
        key=lambda item: (-item[2], item[0]),
    )
    return ordered[:max_chains]


def _format_node_block(node: Mapping[str, Any], *, seen_spans: set[tuple[str, int, int]]) -> tuple[str, tuple[tuple[str, int, int], ...]]:
    active_date = str(node.get("active_date") or "")
    phase = str(node.get("phase") or "").strip()
    matter = str(node.get("matter") or "").strip()
    header = f"[{active_date} | {phase}] {matter}" if phase else f"[{active_date}] {matter}"
    vtext = str(node.get("verified_text") or "").strip()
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


def render_node_chains(
    model: EpisodeNodeReadModel,
    selected_chains: Sequence[tuple[str, str, float]],
    valid_nodes: Mapping[str, Mapping[str, Any]],
    invalid_in_cutoff: set[str],
    *,
    budget: int,
) -> EpisodeNodeSelection:
    """Expand strictly directly selected chains and render atomic plan+outcome units."""
    if budget <= 0 or not selected_chains:
        return EpisodeNodeSelection(materials=(), selected_roots=(), covered_boxes=frozenset())

    materials: list[Material] = []
    selected_roots: list[str] = []
    covered_boxes: set[str] = set()
    used_chars = 0
    seen_spans: set[tuple[str, int, int]] = set()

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
        for node in valid_chain:
            nid = str(node["id"])
            if raw_chain.index(nid) > hit_idx and str(node.get("phase") or "") in OUTCOME_PHASES:
                mandatory_ids.add(nid)

        mandatory_nodes = [node for node in valid_chain if str(node["id"]) in mandatory_ids]
        full_text, full_spans = _render_chain_subset(valid_chain, seen_spans=seen_spans)
        mand_text, mand_spans = _render_chain_subset(mandatory_nodes, seen_spans=seen_spans)

        separator = 2 if materials else 0
        if used_chars + separator + len(full_text) <= budget:
            chosen_nodes = valid_chain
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
            dict.fromkeys(str(node["event_id"]) for node in valid_chain if node.get("event_id"))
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
        covered_boxes.update(chain_box_ids)
        for legacy_id in model.overlap_by_chain.get(chain_root, ()):
            covered_boxes.update(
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
) -> tuple[RecallContextProjection, list[Material]]:
    kept_hits = tuple(
        hit
        for hit in execution.result.hits
        if (hit.document.source_layer, hit.document.document_id) in visible_rendered
        and not (hit.document.event_ids and set(hit.document.event_ids).issubset(covered_boxes))
    )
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

    valid_nodes, invalid_in_cutoff, tainted = _verify_turn_nodes(
        service,
        model,
        before=before,
        today=today,
        excluded=excluded,
        exclude_active_dates=getattr(query, "exclude_active_dates", ()),
        anchor=anchor,
    )
    if not valid_nodes:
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
    )
    if not selection.materials:
        return projection, material_list, lanes

    sources_only = bool(automatic and lanes == ("original",) and "original" in event_fallback)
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
        )

    return updated_proj, [*selection.materials, *remaining_materials], lanes
