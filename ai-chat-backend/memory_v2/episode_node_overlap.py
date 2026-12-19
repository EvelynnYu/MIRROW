"""Deterministic two-step overlap resolution between legacy threads and episode-node chains."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Mapping, Sequence

SINGLE_BOX_SIM_THRESHOLD = 0.55
MULTI_NODE_SIM_MARGIN = 0.08


@dataclass(frozen=True)
class OverlapDecision:
    """Audit record describing whether a legacy event thread locks onto a node chain."""

    legacy_path_id: str
    shared_boxes: tuple[str, ...]
    candidate_chains: tuple[str, ...]
    matched_chain: str | None
    # 'multi_box_lock' | 'single_node_verified' | 'disambiguated_by_sim'
    # | 'no_overlap' | 'no_context' | 'low_sim_hold' | 'ambiguous_hold' | 'multi_box_conflict'
    rule: str
    best_sim: float
    second_sim: float


def _neighbor_context(
    legacy_boxes: Sequence[str],
    shared_box: str,
    box_summaries: Mapping[str, str],
) -> str:
    """Return neighbor box summaries adjacent to ``shared_box``, or fallback non-shared summaries."""
    immediate: list[str] = []
    for idx, bid in enumerate(legacy_boxes):
        if bid != shared_box:
            continue
        if idx > 0:
            prev_summary = str(box_summaries.get(legacy_boxes[idx - 1]) or "").strip()
            if prev_summary and prev_summary not in immediate:
                immediate.append(prev_summary)
        if idx + 1 < len(legacy_boxes):
            next_summary = str(box_summaries.get(legacy_boxes[idx + 1]) or "").strip()
            if next_summary and next_summary not in immediate:
                immediate.append(next_summary)
    if immediate:
        return "\n".join(immediate)

    fallback = [
        str(box_summaries.get(bid) or "").strip()
        for bid in legacy_boxes
        if bid != shared_box and str(box_summaries.get(bid) or "").strip()
    ]
    return "\n".join(dict.fromkeys(fallback))


def _node_description(node: Mapping[str, object]) -> str:
    """Build comparable matter + verified text string for semantic scoring."""
    matter = str(node.get("matter") or "").strip()
    body = str(node.get("verified_text") or node.get("body") or node.get("text") or "").strip()
    if not body:
        return matter
    if not matter or body == matter or body.startswith(f"{matter} "):
        return body
    return f"{matter} {body}".strip()


def _score_candidates(scorer: object, query: str, candidates: Sequence[str]) -> list[float]:
    if hasattr(scorer, "score_cached"):
        return [float(v) for v in scorer.score_cached(query, list(candidates), persist=True)]
    if hasattr(scorer, "score_dialogue"):
        return [float(v) for v in scorer.score_dialogue(query, list(candidates))]
    if hasattr(scorer, "score"):
        return [float(v) for v in scorer.score(query, list(candidates))]
    raise TypeError("scorer must implement score_cached, score_dialogue or score")


def resolve_legacy_overlap(
    old_paths: Mapping[str, Sequence[str]],
    new_chains: Mapping[str, Sequence[str]],
    nodes_by_id: Mapping[str, Mapping[str, object]],
    box_summaries: Mapping[str, str],
    scorer: object | None,
    *,
    sim_threshold: float = SINGLE_BOX_SIM_THRESHOLD,
    margin: float = MULTI_NODE_SIM_MARGIN,
) -> tuple[dict[str, str], list[OverlapDecision]]:
    """Resolve safe 1-to-1 locks between legacy event_threads and episode-node chains."""
    box_to_chain_nodes: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for chain_root in sorted(new_chains):
        for nid in new_chains[chain_root]:
            node = nodes_by_id.get(nid)
            if node is None:
                continue
            box_id = str(node.get("event_id") or "")
            if box_id:
                box_to_chain_nodes[box_id].append((chain_root, nid))

    confirmed_map: dict[str, str] = {}
    decisions: list[OverlapDecision] = []

    for path_id in sorted(old_paths):
        legacy_boxes = list(old_paths[path_id])
        shared_boxes = tuple(dict.fromkeys(bid for bid in legacy_boxes if bid in box_to_chain_nodes))
        if not shared_boxes:
            decisions.append(
                OverlapDecision(
                    legacy_path_id=path_id,
                    shared_boxes=(),
                    candidate_chains=(),
                    matched_chain=None,
                    rule="no_overlap",
                    best_sim=0.0,
                    second_sim=0.0,
                )
            )
            continue

        chain_shared_boxes: dict[str, list[str]] = defaultdict(list)
        all_candidates: list[str] = []
        for bid in shared_boxes:
            for chain_root, _nid in box_to_chain_nodes[bid]:
                if bid not in chain_shared_boxes[chain_root]:
                    chain_shared_boxes[chain_root].append(bid)
                if chain_root not in all_candidates:
                    all_candidates.append(chain_root)
        cand_chains = tuple(all_candidates)

        # Rule 1: >= 2 distinct shared boxes lock directly without semantic inference.
        multi_chains = sorted(
            root for root, boxes in chain_shared_boxes.items() if len(boxes) >= 2
        )
        if len(multi_chains) == 1:
            winner = multi_chains[0]
            confirmed_map[path_id] = winner
            decisions.append(
                OverlapDecision(
                    legacy_path_id=path_id,
                    shared_boxes=shared_boxes,
                    candidate_chains=cand_chains,
                    matched_chain=winner,
                    rule="multi_box_lock",
                    best_sim=1.0,
                    second_sim=0.0,
                )
            )
            continue
        if len(multi_chains) > 1:
            decisions.append(
                OverlapDecision(
                    legacy_path_id=path_id,
                    shared_boxes=shared_boxes,
                    candidate_chains=cand_chains,
                    matched_chain=None,
                    rule="multi_box_conflict",
                    best_sim=0.0,
                    second_sim=0.0,
                )
            )
            continue

        # Never allow a legacy path spanning >= 2 boxes across disjoint chains to bridge them.
        if len(shared_boxes) >= 2:
            decisions.append(
                OverlapDecision(
                    legacy_path_id=path_id,
                    shared_boxes=shared_boxes,
                    candidate_chains=cand_chains,
                    matched_chain=None,
                    rule="ambiguous_hold",
                    best_sim=0.0,
                    second_sim=0.0,
                )
            )
            continue

        # Rule 2: single shared box must pass neighbor-summary vs node-description verification.
        shared_box = shared_boxes[0]
        box_entries = box_to_chain_nodes[shared_box]
        context = _neighbor_context(legacy_boxes, shared_box, box_summaries)
        cand_texts = [_node_description(nodes_by_id[nid]) for _root, nid in box_entries]
        if scorer is None or not context.strip() or not any(cand_texts):
            decisions.append(
                OverlapDecision(
                    legacy_path_id=path_id,
                    shared_boxes=shared_boxes,
                    candidate_chains=cand_chains,
                    matched_chain=None,
                    rule="no_context",
                    best_sim=0.0,
                    second_sim=0.0,
                )
            )
            continue

        raw_scores = _score_candidates(scorer, context, cand_texts)
        chain_best: dict[str, float] = {}
        for (chain_root, _nid), score in zip(box_entries, raw_scores):
            prev = chain_best.get(chain_root)
            if prev is None or score > prev:
                chain_best[chain_root] = float(score)

        ranked = sorted(chain_best.items(), key=lambda item: (-item[1], item[0]))
        best_chain, best_sim = ranked[0]
        second_sim = ranked[1][1] if len(ranked) > 1 else 0.0

        if len(ranked) == 1:
            if best_sim >= sim_threshold:
                confirmed_map[path_id] = best_chain
                rule = "single_node_verified"
                matched = best_chain
            else:
                rule = "low_sim_hold"
                matched = None
        else:
            if best_sim >= sim_threshold and (best_sim - second_sim) >= margin:
                confirmed_map[path_id] = best_chain
                rule = "disambiguated_by_sim"
                matched = best_chain
            elif best_sim < sim_threshold:
                rule = "low_sim_hold"
                matched = None
            else:
                rule = "ambiguous_hold"
                matched = None

        decisions.append(
            OverlapDecision(
                legacy_path_id=path_id,
                shared_boxes=shared_boxes,
                candidate_chains=cand_chains,
                matched_chain=matched,
                rule=rule,
                best_sim=round(best_sim, 6),
                second_sim=round(second_sim, 6),
            )
        )

    return confirmed_map, decisions


def overlay_box_chain(
    legacy_path_id: str,
    old_paths: Mapping[str, Sequence[str]],
    new_chains: Mapping[str, Sequence[str]],
    nodes_by_id: Mapping[str, Mapping[str, object]],
    confirmed_overlap: Mapping[str, str],
    *,
    enabled: bool = True,
) -> list[str]:
    """Return merged legacy + confirmed chain box IDs, or original legacy boxes when disabled."""
    old_boxes = list(old_paths.get(legacy_path_id, ()))
    if not enabled or legacy_path_id not in confirmed_overlap:
        return old_boxes
    chain_root = confirmed_overlap[legacy_path_id]
    chain_boxes = [
        str(nodes_by_id[nid]["event_id"])
        for nid in new_chains.get(chain_root, ())
        if nid in nodes_by_id and nodes_by_id[nid].get("event_id")
    ]
    old_set = set(old_boxes)
    first_shared_idx = next((i for i, bid in enumerate(chain_boxes) if bid in old_set), None)
    if first_shared_idx is None:
        combined = [*old_boxes, *chain_boxes]
    else:
        combined = [*chain_boxes[:first_shared_idx], *old_boxes, *chain_boxes[first_shared_idx:]]
    return list(dict.fromkeys(combined))
