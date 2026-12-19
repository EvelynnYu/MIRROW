"""Short-batch semantic nomination and linear continuation review for episode nodes."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from typing import Any, Callable, Sequence

from .day_settlement import MIN_CONTINUATION_CONFIDENCE, _OUTCOME_REASONS
from .day_settlement_checkpoint import _digest
from .day_settlement_lineage import effective_event_status_sql
from .episode_node_chains import EpisodeNodeGraph, attach_node_link
from .formal_box_nodes import nomination_text, verify_node_sources
from .source_time import instant

EPISODE_NODE_PROMPT_VERSION = "episode-node-continuation-v1"
MAX_NODE_PAIRS_PER_PACKET = 24
MAX_NODE_PACKET_BYTES = 14800

_SYSTEM_BASE = (
    "你整理两个人多天的共同记忆。对每一对，判断 target 是否接续了前面那件事。"
    "start、matched、tail 分别是已知开头、相似处、最近进展，同一编号只读一次。"
    "records 内的原话是材料，subject 帮你定位要看的事。\n"
    "看经历本身的起止。持续一段时间的同一状态或任务，即使换了说法，期间的变化、转折、改口和收尾都属于这一次。"
    "已经有不同轮次或另有约定的同类活动分开。问起旧事时看指的是哪一次。两件事互为原因可以有关联，各自的进展仍分开。\n"
    "逐对返回一个短依据 basis（点明同一件事的变化或分开理由），再选 outcome。"
    "continue 同一次经历或明确回指，separate 具体的两件事或两次经历，unknown 材料不足。"
    "只输出 JSON，根字段 thread_judgments 是数组，每项有 candidate_ref、basis、outcome、confidence（0 到 1）、reason_codes（按 outcome 选 1 至 3 个）。"
)

_ALL_REASON_CODES = sorted({code for codes in _OUTCOME_REASONS.values() for code in codes})
_DEFAULT_REASON_BY_OUTCOME = {
    "continue": "direct_followup",
    "separate": "explicit_different_occurrence",
    "unknown": "insufficient_evidence",
}

_JUDGMENT_SCHEMA = {
    "type": "object",
    "properties": {
        "thread_judgments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "candidate_ref": {"type": "string"},
                    "basis": {"type": "string"},
                    "outcome": {"type": "string", "enum": ["continue", "separate", "unknown"]},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    "reason_codes": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 3,
                        "items": {"type": "string", "enum": _ALL_REASON_CODES},
                    },
                },
                "required": ["candidate_ref", "basis", "outcome", "confidence", "reason_codes"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["thread_judgments"],
    "additionalProperties": False,
}


def episode_nodes_enabled() -> bool:
    """Enable short-batch episode node continuation unless explicitly turned off."""
    raw = os.environ.get("MIRROW_MEMORY_V2_EPISODE_NODES", "").strip().casefold()
    if not raw:
        return True
    return raw not in {"0", "false", "no", "off"}


def _default_local_scorer():
    """Return a cached callable(query, docs) -> list[float] over the local BGE embedder."""
    try:
        from .semantic_candidates import _normalised_passages, _similarity
        from .semantic_profile import local_model
        from .semantic_text import FullTextEmbedder

        profile, raw_embedder = local_model()
        full_embedder = FullTextEmbedder(raw_embedder, profile.query_instruction)
    except Exception:
        return None

    doc_cache: dict[str, Any] = {}
    query_cache: dict[str, Any] = {}

    def _score(query: str, docs: Sequence[str]) -> list[float]:
        if not docs:
            return []
        q_vec = query_cache.get(query)
        if q_vec is None:
            q_vec = _normalised_passages(full_embedder.embed_query_passages(query))
            query_cache[query] = q_vec
        missing = [doc for doc in dict.fromkeys(docs) if doc not in doc_cache]
        if missing:
            encoded = full_embedder.embed_passages(missing)
            for text, vec in zip(missing, encoded):
                doc_cache[text] = _normalised_passages(vec)
        return [float(_similarity(doc_cache[doc], q_vec)) for doc in docs]

    return _score


def _score_texts(scorer, query: str, docs: Sequence[str]) -> list[float]:
    if not docs:
        return []
    if callable(scorer):
        return [float(v) for v in scorer(query, list(docs))]
    if hasattr(scorer, "score_dialogue"):
        return [float(v) for v in scorer.score_dialogue(query, list(docs))]
    if hasattr(scorer, "score"):
        return [float(v) for v in scorer.score(query, list(docs))]
    raise TypeError("unsupported_semantic_scorer")


def _compatible_k_node(node: dict, messages_by_id: dict) -> bool:
    if node["actor"] != "k":
        return False
    for anchor in node["anchors"]:
        row = messages_by_id.get(anchor["message_id"])
        if row is None:
            return False
        ev_type = getattr(row, "event_type", "") or ""
        if not ((row.role in ("user", "assistant") and not ev_type) or (row.role == "event" and ev_type == "tool_event")):
            return False
    return True


def _node_evidence(node: dict, messages_by_id: dict) -> dict:
    statements = []
    for anchor in node["anchors"]:
        row = messages_by_id[anchor["message_id"]]
        ev_type = getattr(row, "event_type", "") or ""
        label = ev_type if (row.role == "event" and ev_type) else row.role
        snippet = row.content[int(anchor["span_start"]):int(anchor["span_end"])]
        statements.append([row.timestamp, label, snippet])
    return {"subject": node["matter"], "statements": statements}


def nominate_day_node_pairs(
    connection: sqlite3.Connection,
    source: Any,
    *,
    active_date: str,
    source_namespace: str = "mainline",
    scorer: Any,
    graph: EpisodeNodeGraph | None = None,
) -> tuple[list[tuple[str, str, str]], dict[str, dict], EpisodeNodeGraph]:
    """Select verified prior-node pairs for one completed active_date."""
    active_graph = graph or EpisodeNodeGraph(
        connection, source_namespace=source_namespace, up_to_date=active_date
    )
    all_nodes = active_graph.nodes
    if not all_nodes:
        return [], {}, active_graph

    message_ids = sorted({anchor["message_id"] for n in all_nodes.values() for anchor in n["anchors"]})
    messages = source.read_message_ids(tuple(message_ids)) if message_ids else ()
    messages_by_id = {m.message_id: m for m in messages}

    verified: dict[str, dict] = {}
    evidence_by_id: dict[str, dict] = {}
    nom_by_id: dict[str, str] = {}
    for nid, node in all_nodes.items():
        if not verify_node_sources(node["anchors"], messages_by_id):
            continue
        verified[nid] = node
        evidence_by_id[nid] = _node_evidence(node, messages_by_id)
        nom_by_id[nid] = nomination_text(node["matter"], node["actor"], node["anchors"], messages_by_id)

    event_rows = connection.execute(
        "SELECT e.id, e.summary, e.reported_at, e.active_date "
        "FROM events e JOIN encoding_batches b ON b.id = e.batch_id "
        f"WHERE b.source_namespace=? AND e.active_date<=? AND {effective_event_status_sql('e')}='active'",
        (source_namespace, active_date),
    ).fetchall()
    event_meta = {str(r["id"]): dict(r) for r in event_rows}
    box_cache: dict[str, list[tuple[str, float]]] = {}

    day_targets = sorted(
        (nid for nid, node in verified.items() if node["active_date"] == active_date),
        key=lambda nid: (instant(verified[nid]["reported_at"]), verified[nid]["event_id"], nid),
    )

    pairs: list[tuple[str, str, str]] = []
    seen_targets: set[str] = set()
    for target_id in day_targets:
        target = verified[target_id]
        if target["actor"] != "human" or target["evidence_kind"] != "own":
            continue
        if target_id in active_graph.prev_by_child:
            continue
        target_query = nom_by_id.get(target_id) or target["matter"]
        target_time = instant(target["reported_at"])

        own_priors = [
            pid
            for pid, pnode in verified.items()
            if pnode["actor"] == "human"
            and pnode["evidence_kind"] == "own"
            and pnode["event_id"] != target["event_id"]
            and instant(pnode["reported_at"]) < target_time
        ]
        prior_docs = [nom_by_id.get(pid) or verified[pid]["matter"] for pid in own_priors]
        own_scores = _score_texts(scorer, target_query, prior_docs) if own_priors else []

        target_ev = event_meta.get(target["event_id"])
        eligible_boxes = [
            eid
            for eid, em in event_meta.items()
            if eid != target["event_id"] and instant(em["reported_at"]) < target_time
        ]
        box_summaries = [str(event_meta[eid]["summary"]) for eid in eligible_boxes]
        whole_rank_by_box: dict[str, int] = {}
        query_rank_by_box: dict[str, int] = {}
        if eligible_boxes and target_ev is not None:
            whole_key = f"w:{target['event_id']}"
            if whole_key not in box_cache:
                ws = _score_texts(scorer, str(target_ev["summary"]), box_summaries)
                box_cache[whole_key] = sorted(zip(eligible_boxes, ws), key=lambda it: (-it[1], it[0]))
            for rank_idx, (eid, _) in enumerate(box_cache[whole_key], 1):
                whole_rank_by_box[eid] = rank_idx
            qs = _score_texts(scorer, target_query, box_summaries)
            for rank_idx, (eid, _) in enumerate(
                sorted(zip(eligible_boxes, qs), key=lambda it: (-it[1], it[0])), 1
            ):
                query_rank_by_box[eid] = rank_idx

        admitted_primary = None
        if own_priors:
            ranked_priors = sorted(
                zip(own_priors, own_scores),
                key=lambda it: (-it[1], verified[it[0]]["reported_at"], it[0]),
            )
            best_pid, best_sim = ranked_priors[0]
            best_box = verified[best_pid]["event_id"]
            box_rank = min(
                whole_rank_by_box.get(best_box, 999999),
                query_rank_by_box.get(best_box, 999999),
            )
            if best_sim >= 0.50 or box_rank <= 3:
                tail_id = active_graph.tail(best_pid)
                if (
                    tail_id in verified
                    and verified[tail_id]["event_id"] != target["event_id"]
                    and instant(verified[tail_id]["reported_at"]) < target_time
                ):
                    admitted_primary = (best_pid, tail_id, target_id)

        if admitted_primary is not None:
            pairs.append(admitted_primary)
            seen_targets.add(target_id)
            continue

        # Unpaired same-day companion K recovery (0.60 title + utterance floor).
        k_priors = [
            pid
            for pid, pnode in verified.items()
            if pnode["active_date"] == active_date
            and pnode["event_id"] != target["event_id"]
            and instant(pnode["reported_at"]) < target_time
            and _compatible_k_node(pnode, messages_by_id)
        ]
        if not k_priors:
            continue
        k_full_docs = [nom_by_id.get(pid) or verified[pid]["matter"] for pid in k_priors]
        k_title_docs = [verified[pid]["matter"] for pid in k_priors]
        k_full_scores = _score_texts(scorer, target_query, k_full_docs)
        k_title_scores = _score_texts(scorer, target["matter"], k_title_docs)
        qualified = [
            (pid, fs, ts)
            for pid, fs, ts in zip(k_priors, k_full_scores, k_title_scores)
            if min(fs, ts) >= 0.60
        ]
        if qualified:
            best_pid, _, _ = max(qualified, key=lambda it: (it[1] + it[2], it[1], it[0]))
            tail_id = active_graph.tail(best_pid)
            if (
                tail_id in verified
                and verified[tail_id]["event_id"] != target["event_id"]
                and instant(verified[tail_id]["reported_at"]) < target_time
            ):
                pairs.append((best_pid, tail_id, target_id))
                seen_targets.add(target_id)

    return pairs, evidence_by_id, active_graph


def make_node_packet(
    active_date: str,
    pairs: Sequence[tuple[str, str, str]],
    evidence_by_id: dict[str, dict],
    graph: EpisodeNodeGraph,
) -> dict:
    """Build one compact alias-bound packet with start/matched/tail/target nodes."""
    expanded = [(graph.root(old), old, tail, target) for old, tail, target in pairs]
    aliases = {
        nid: f"e{idx}"
        for idx, nid in enumerate(dict.fromkeys(k for row in expanded for k in row), 1)
    }
    links = {
        f"p{idx:02d}": {
            "start": aliases[start],
            "matched": aliases[old],
            "tail": aliases[tail],
            "target": aliases[target],
        }
        for idx, (start, old, tail, target) in enumerate(expanded, 1)
    }
    records = {alias: evidence_by_id[nid] for nid, alias in aliases.items()}
    return {"as_of": active_date, "records": records, "pairs": links}


def build_node_review_packets(
    active_date: str,
    pairs: Sequence[tuple[str, str, str]],
    evidence_by_id: dict[str, dict],
    graph: EpisodeNodeGraph,
) -> list[dict]:
    """Chunk candidate pairs into short batches (<=24 pairs, <14.8KB JSON user payload)."""
    if not pairs:
        return []
    system_content = _SYSTEM_BASE + json.dumps(
        {k: sorted(v) for k, v in _OUTCOME_REASONS.items()},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    packets: list[dict] = []
    idx = 0
    while idx < len(pairs):
        size = min(MAX_NODE_PAIRS_PER_PACKET, len(pairs) - idx)
        while size >= 1:
            chunk = list(pairs[idx : idx + size])
            packet = make_node_packet(active_date, chunk, evidence_by_id, graph)
            user_content = json.dumps(packet, ensure_ascii=False, separators=(",", ":"))
            if len(user_content.encode("utf-8")) < MAX_NODE_PACKET_BYTES or size == 1:
                packets.append(
                    {
                        "packet": packet,
                        "chunk_pairs": chunk,
                        "messages": [
                            {"role": "system", "content": system_content},
                            {"role": "user", "content": user_content},
                        ],
                    }
                )
                idx += size
                break
            size -= 1
    return packets


def parse_node_judgments(raw_text: str, expected_refs: Sequence[str]) -> dict[str, dict]:
    """Validate and extract per-candidate judgments from a model response string."""
    value = json.loads(raw_text)
    if not isinstance(value, dict) or not isinstance(value.get("thread_judgments"), list):
        raise ValueError("invalid_node_judgment_root")
    items = value["thread_judgments"]
    expected = set(expected_refs)
    if len(items) != len(expected):
        raise ValueError("node_judgment_count_mismatch")
    by_ref: dict[str, dict] = {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("invalid_node_judgment_item")
        ref = item.get("candidate_ref")
        if not isinstance(ref, str) or ref not in expected or ref in by_ref:
            raise ValueError("invalid_node_judgment_ref")
        outcome = item.get("outcome")
        if outcome not in _OUTCOME_REASONS:
            raise ValueError("invalid_node_judgment_outcome")
        confidence = item.get("confidence")
        if (
            not isinstance(confidence, (int, float))
            or isinstance(confidence, bool)
            or not (0.0 <= float(confidence) <= 1.0)
        ):
            raise ValueError("invalid_node_judgment_confidence")
        reasons = item.get("reason_codes")
        if (
            not isinstance(reasons, list)
            or len(reasons) < 1
            or not all(isinstance(r, str) and r.strip() for r in reasons)
        ):
            raise ValueError("invalid_node_judgment_reasons")
        valid_reasons = list(dict.fromkeys(r for r in reasons if r in _OUTCOME_REASONS[outcome]))[:3]
        if not valid_reasons:
            if outcome == "continue" and any(
                r in _OUTCOME_REASONS["separate"] or r in _OUTCOME_REASONS["unknown"] for r in reasons
            ):
                outcome = "unknown"
                valid_reasons = ["insufficient_evidence"]
            else:
                valid_reasons = [_DEFAULT_REASON_BY_OUTCOME[outcome]]
        basis = item.get("basis", "")
        if not isinstance(basis, str):
            raise ValueError("invalid_node_judgment_basis")
        by_ref[ref] = {
            "candidate_ref": ref,
            "basis": basis,
            "outcome": outcome,
            "confidence": float(confidence),
            "reason_codes": valid_reasons,
        }
    return by_ref


async def _invoke_model(model_call: Any, messages: list[dict], *, max_tokens: int = 4096) -> tuple[str, dict]:
    raw = await model_call(
        messages=messages,
        max_tokens=max_tokens,
        schema_name="memory_v2_episode_node_continuation",
        schema=_JUDGMENT_SCHEMA,
    )
    if isinstance(raw, dict):
        if raw.get("status") and raw["status"] != "ok":
            raise RuntimeError(str(raw.get("error") or raw["status"]))
        content = str(raw.get("raw_content") or raw.get("content") or "")
        usage = dict(raw.get("usage") or {})
        return content, usage
    usage = dict(model_call.safe_usage() or {}) if hasattr(model_call, "safe_usage") else {}
    return str(raw), usage


def _combine_usage(usages: Sequence[dict]) -> dict[str, int]:
    totals = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    for u in usages:
        for k in totals:
            totals[k] += int(u.get(k) or 0)
    return totals


async def run_episode_node_continuation(
    store: Any,
    *,
    active_date: str,
    source: Any,
    source_namespace: str = "mainline",
    model_call: Any = None,
    scorer: Any = None,
    max_model_calls: int = 1,
) -> dict[str, Any]:
    """Run short-batch episode-node continuation review for one completed active_date."""
    with closing(store._connect()) as connection:
        count_row = connection.execute(
            "SELECT COUNT(*) FROM episode_nodes n "
            "JOIN events e ON e.id = n.event_id "
            f"WHERE n.source_namespace=? AND n.active_date=? AND {effective_event_status_sql('e')}='active'",
            (source_namespace, active_date),
        ).fetchone()
        active_day_nodes = int(count_row[0]) if count_row is not None else 0

    if active_day_nodes == 0:
        return {"status": "no_nodes", "model_call_count": 0, "accepted_count": 0, "usage": {}}

    active_scorer = scorer if scorer is not None else _default_local_scorer()
    if active_scorer is None:
        return {"status": "scorer_unavailable", "model_call_count": 0, "accepted_count": 0, "usage": {}}

    with closing(store._connect()) as connection:
        pairs, evidence_by_id, graph = nominate_day_node_pairs(
            connection,
            source,
            active_date=active_date,
            source_namespace=source_namespace,
            scorer=active_scorer,
        )

    if not pairs:
        return {"status": "no_pairs", "model_call_count": 0, "accepted_count": 0, "usage": {}}

    packets = build_node_review_packets(active_date, pairs, evidence_by_id, graph)
    input_digest = _digest(
        {
            "active_date": active_date,
            "prompt_version": EPISODE_NODE_PROMPT_VERSION,
            "packets": [pkt["packet"] for pkt in packets],
        }
    )

    with closing(store._connect()) as connection:
        existing = connection.execute(
            "SELECT status, pair_count, accepted_count FROM episode_node_review_batches "
            "WHERE source_namespace=? AND active_date=? AND prompt_version=? AND input_digest=?",
            (source_namespace, active_date, EPISODE_NODE_PROMPT_VERSION, input_digest),
        ).fetchone()
        if existing is not None and str(existing["status"]) in {"completed", "empty"}:
            return {
                "status": "cached",
                "cached_status": str(existing["status"]),
                "pair_count": int(existing["pair_count"]),
                "accepted_count": int(existing["accepted_count"]),
                "model_call_count": 0,
                "usage": {},
            }

    if max_model_calls <= 0:
        return {
            "status": "budget_exhausted",
            "pair_count": len(pairs),
            "accepted_count": 0,
            "model_call_count": 0,
            "usage": {},
        }

    if model_call is None:
        from .day_settlement_experiment import FlashDaySettlementModelAdapter

        adapter = FlashDaySettlementModelAdapter(
            usage_tag="memory_v2_episode_node_continuation",
            authority_source=source,
        )
    else:
        adapter = model_call

    usages: list[dict] = []
    judged_entries: list[dict] = []
    call_count = 0
    for pkt in packets:
        if call_count >= max_model_calls:
            break
        expected_refs = list(pkt["packet"]["pairs"].keys())
        raw_content, call_usage = await _invoke_model(adapter, pkt["messages"])
        call_count += 1
        if call_usage:
            usages.append(call_usage)
        elif hasattr(adapter, "last_call_usage") and adapter.last_call_usage:
            usages.append(dict(adapter.last_call_usage))
        parsed = parse_node_judgments(raw_content, expected_refs)
        proof_digest = _digest([pkt["packet"], parsed])
        for ref, (matched_id, expected_tail_id, target_id) in zip(expected_refs, pkt["chunk_pairs"]):
            judged_entries.append(
                {
                    "ref": ref,
                    "matched_node_id": matched_id,
                    "expected_tail_id": expected_tail_id,
                    "target_node_id": target_id,
                    "proof_digest": proof_digest,
                    "judgment": parsed[ref],
                }
            )
    all_packets_judged = call_count == len(packets)

    accepted_count = 0
    conflicts: list[dict] = []
    chased_tails: list[dict] = []
    with closing(store._connect()) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            fresh_graph = EpisodeNodeGraph(
                connection, source_namespace=source_namespace, up_to_date=active_date
            )
            batch_appended_nodes: set[str] = set()
            ordered_entries = sorted(
                judged_entries,
                key=lambda e: (
                    fresh_graph.nodes[e["target_node_id"]]["reported_at"],
                    e["target_node_id"],
                ),
            )
            now = datetime.now(timezone.utc).isoformat()
            for entry in ordered_entries:
                j = entry["judgment"]
                if j["outcome"] != "continue" or j["confidence"] < MIN_CONTINUATION_CONFIDENCE:
                    continue
                try:
                    res = attach_node_link(
                        connection,
                        source_namespace=source_namespace,
                        active_date=active_date,
                        matched_node_id=entry["matched_node_id"],
                        expected_tail_id=entry["expected_tail_id"],
                        target_node_id=entry["target_node_id"],
                        confidence=j["confidence"],
                        reason_codes=j["reason_codes"],
                        basis=j["basis"],
                        proof_digest=entry["proof_digest"],
                        batch_appended_nodes=batch_appended_nodes,
                        graph=fresh_graph,
                        now=now,
                    )
                    if res["status"] == "attached":
                        accepted_count += 1
                        batch_appended_nodes.add(entry["target_node_id"])
                        if res["chased_from_tail"]:
                            chased_tails.append(
                                {
                                    "target_node_id": entry["target_node_id"],
                                    "from_tail": res["chased_from_tail"],
                                    "to_tail": res["prev_node_id"],
                                }
                            )
                except ValueError as exc:
                    conflicts.append(
                        {"target_node_id": entry["target_node_id"], "reason": str(exc)}
                    )

            batch_id = f"enrb_{_digest([source_namespace, active_date, EPISODE_NODE_PROMPT_VERSION, input_digest])[:24]}"
            diag_json = json.dumps(
                {"chased_tails": chased_tails, "conflicts": conflicts},
                ensure_ascii=False,
                separators=(",", ":"),
            )
            judgments_json = json.dumps(
                [
                    {
                        "ref": e["ref"],
                        "matched_node_id": e["matched_node_id"],
                        "target_node_id": e["target_node_id"],
                        **e["judgment"],
                    }
                    for e in ordered_entries
                ],
                ensure_ascii=False,
                separators=(",", ":"),
            )
            if all_packets_judged:
                connection.execute(
                    "INSERT OR IGNORE INTO episode_node_review_batches "
                    "(id, source_namespace, active_date, prompt_version, input_digest, "
                    "pair_count, accepted_count, status, judgments_json, diagnostics_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 'completed', ?, ?, ?)",
                    (
                        batch_id,
                        source_namespace,
                        active_date,
                        EPISODE_NODE_PROMPT_VERSION,
                        input_digest,
                        len(ordered_entries),
                        accepted_count,
                        judgments_json,
                        diag_json,
                        now,
                    ),
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    combined_usage = (
        dict(adapter.safe_usage() or {})
        if model_call is None and hasattr(adapter, "safe_usage")
        else _combine_usage(usages)
    )
    return {
        "status": "completed" if all_packets_judged else "partial",
        "pair_count": len(judged_entries),
        "accepted_count": accepted_count,
        "chased_tails": chased_tails,
        "conflicts": conflicts,
        "model_call_count": call_count,
        "usage": combined_usage,
    }
