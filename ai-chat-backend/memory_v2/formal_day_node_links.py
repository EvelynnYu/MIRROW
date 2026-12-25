"""Crash-safe frozen snapshots and atomic link commits for whole-day direct episode nodes."""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Callable, Mapping, Sequence

from .day_settlement_checkpoint import _digest, atomic_write
from .day_settlement_lineage import effective_event_status_sql
from .episode_node_chains import EpisodeNodeGraph, attach_node_link
from .episode_node_continuation import (
    _day_source_version_digest,
    _insert_durable_judgment,
    _write_day_completed_batch,
    find_deterministic_entity_links,
)
from .formal_box_policy import FINAL_VERSION
from .formal_day_nodes import DAY_NODES_DIRECT_PROMPT_VERSION
from .source_time import instant

_LINK_BATCH_KIND = FINAL_VERSION + ":day_nodes:v2"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _norm_matter(text: str) -> str:
    return "".join(str(text or "").split()).casefold()


def snapshot_path_for_day(
    directory: str | Path,
    *,
    active_date: str,
    source_namespace: str,
    day_authority_digest: str,
) -> Path:
    ident = _digest([active_date, source_namespace, day_authority_digest, _LINK_BATCH_KIND])[:24]
    return Path(directory) / f"day_nodes_v2_{ident}.snapshot.json"


def _read_matching_snapshot(
    path: Path,
    *,
    active_date: str,
    source_namespace: str,
    day_authority_digest: str,
) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if (
        data.get("active_date") != active_date
        or data.get("source_namespace") != source_namespace
        or data.get("day_authority_digest") != day_authority_digest
        or data.get("kind") != _LINK_BATCH_KIND
    ):
        return None
    return data


def load_or_freeze_day_nodes_snapshot(
    directory: str | Path,
    *,
    active_date: str,
    source_namespace: str,
    day_authority_digest: str,
    loader: Callable[[], dict[str, Any]],
) -> tuple[Path, dict[str, Any]]:
    """Load an immutable candidate snapshot for day_nodes:v2 or create one cleanly."""
    path = snapshot_path_for_day(
        directory,
        active_date=active_date,
        source_namespace=source_namespace,
        day_authority_digest=day_authority_digest,
    )
    existing = _read_matching_snapshot(
        path,
        active_date=active_date,
        source_namespace=source_namespace,
        day_authority_digest=day_authority_digest,
    )
    if existing is not None:
        return path, existing
    fresh = loader()
    snapshot = {
        "kind": _LINK_BATCH_KIND,
        "active_date": active_date,
        "source_namespace": source_namespace,
        "day_authority_digest": day_authority_digest,
        "active_open_loops": list(fresh.get("active_open_loops") or ()),
        "recent_chain_tails": list(fresh.get("recent_chain_tails") or ()),
        "prior_day_nodes": list(fresh.get("prior_day_nodes") or ()),
        "pending_plan": None,
        "created_at": _now_iso(),
    }
    atomic_write(path, snapshot)
    return path, snapshot


def save_day_nodes_pending_plan(
    snapshot_path: Path,
    *,
    active_date: str,
    source_namespace: str,
    day_authority_digest: str,
    pending_plan: Mapping[str, Any],
) -> None:
    """Persist pending link proposals before committing events/nodes for crash recovery."""
    existing = _read_matching_snapshot(
        snapshot_path,
        active_date=active_date,
        source_namespace=source_namespace,
        day_authority_digest=day_authority_digest,
    ) or {
        "kind": _LINK_BATCH_KIND,
        "active_date": active_date,
        "source_namespace": source_namespace,
        "day_authority_digest": day_authority_digest,
        "active_open_loops": [],
        "recent_chain_tails": [],
        "prior_day_nodes": [],
        "created_at": _now_iso(),
    }
    existing["pending_plan"] = dict(pending_plan)
    atomic_write(snapshot_path, existing)


def load_day_nodes_pending_plan(
    directory: str | Path,
    *,
    active_date: str,
    source_namespace: str,
    day_authority_digest: str,
) -> dict[str, Any] | None:
    """Read persisted day_nodes:v2 proposals and per-batch node plans when recovering mid-commit."""
    path = snapshot_path_for_day(
        directory,
        active_date=active_date,
        source_namespace=source_namespace,
        day_authority_digest=day_authority_digest,
    )
    snap = _read_matching_snapshot(
        path,
        active_date=active_date,
        source_namespace=source_namespace,
        day_authority_digest=day_authority_digest,
    )
    if snap is None or not isinstance(snap.get("pending_plan"), dict):
        return None
    return dict(snap["pending_plan"])


def load_committed_day_nodes(
    db_path: str | Path,
    *,
    source_namespace: str,
    active_date: str,
) -> list[dict[str, Any]]:
    """Read already-committed active episode nodes for prior cached batches on the same day."""
    path = Path(db_path)
    if not path.is_file():
        return []
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=15)) as conn:
            conn.row_factory = sqlite3.Row
            tables = {
                str(r[0])
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "episode_nodes" not in tables:
                return []
            rows = conn.execute(
                "SELECT n.id, n.event_id, n.local_id, n.actor, n.matter, n.phase, n.reported_at, "
                "e.summary, e.attributes_json "
                "FROM episode_nodes n "
                "JOIN events e ON e.id = n.event_id "
                f"WHERE n.source_namespace=? AND n.active_date=? AND {effective_event_status_sql('e')}='active' "
                "ORDER BY n.reported_at, n.id",
                (source_namespace, active_date),
            ).fetchall()
    except sqlite3.Error:
        return []
    items: list[dict[str, Any]] = []
    for row in rows:
        attrs = json.loads(str(row["attributes_json"] or "{}"))
        items.append(
            {
                "node_id": str(row["id"]),
                "event_id": str(row["event_id"]),
                "box_id": str(attrs.get("formal_box_group_id") or ""),
                "local_id": str(row["local_id"]),
                "actor": str(row["actor"]),
                "matter": str(row["matter"]),
                "phase": str(row["phase"] or ""),
                "reported_at": str(row["reported_at"]),
                "summary": str(row["summary"] or "")[:80],
            }
        )
    return items


def has_completed_direct_links_batch(
    connection: sqlite3.Connection,
    *,
    source_namespace: str,
    active_date: str,
    source_version_digest: str,
    prompt_version: str = DAY_NODES_DIRECT_PROMPT_VERSION,
) -> bool:
    tables = {
        str(r[0])
        for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "episode_node_review_batches" not in tables:
        return False
    rows = connection.execute(
        "SELECT diagnostics_json FROM episode_node_review_batches "
        "WHERE source_namespace=? AND active_date=? AND prompt_version=? AND status IN ('completed', 'empty')",
        (source_namespace, active_date, prompt_version),
    ).fetchall()
    for row in rows:
        diag = json.loads(str(row["diagnostics_json"] or "{}"))
        if str(diag.get("source_version_digest") or "") == source_version_digest:
            return True
    return False


def _load_day_node_lookup(
    connection: sqlite3.Connection,
    *,
    source_namespace: str,
    active_date: str,
) -> tuple[dict[tuple[str, str, str], dict[str, Any]], dict[str, dict[str, Any]], int]:
    rows = connection.execute(
        "SELECT n.id, n.event_id, n.local_id, n.matter, n.phase, n.reported_at, "
        "e.attributes_json, eb.source_digest AS batch_source_digest "
        "FROM episode_nodes n "
        "JOIN events e ON e.id = n.event_id "
        "LEFT JOIN encoding_batches eb ON eb.id = e.batch_id "
        f"WHERE n.source_namespace=? AND n.active_date=? AND {effective_event_status_sql('e')}='active' "
        "ORDER BY n.reported_at, n.id",
        (source_namespace, active_date),
    ).fetchall()
    by_triple: dict[tuple[str, str, str], dict[str, Any]] = {}
    by_node_id: dict[str, dict[str, Any]] = {}
    for row in rows:
        attrs = json.loads(str(row["attributes_json"] or "{}"))
        raw_box_id = str(attrs.get("formal_box_group_id") or "")
        item = {
            "id": str(row["id"]),
            "event_id": str(row["event_id"]),
            "local_id": str(row["local_id"]),
            "matter": str(row["matter"]),
            "phase": str(row["phase"] or ""),
            "reported_at": str(row["reported_at"]),
            "raw_box_id": raw_box_id,
            "batch_source_digest": str(row["batch_source_digest"] or ""),
        }
        by_triple[(item["batch_source_digest"], raw_box_id, item["local_id"])] = item
        by_node_id[item["id"]] = item
    return by_triple, by_node_id, len(rows)


def commit_day_node_links(
    store: Any,
    *,
    source: Any,
    source_namespace: str,
    active_date: str,
    day_authority_digest: str,
    pending_plan: Mapping[str, Any] | None,
    enable_direct_links: bool = True,
) -> dict[str, Any]:
    """Attach deterministic ID links first, then whole-day direct links atomically."""
    plan = dict(pending_plan or {})
    prompt_version = str(plan.get("prompt_version") or DAY_NODES_DIRECT_PROMPT_VERSION)
    raw_proposals = list(plan.get("proposals") or ())
    uncertain_specs = list(plan.get("uncertain_nodes") or ())
    dropped_links = list(plan.get("dropped_links") or ())
    node_contract_error = str(plan.get("node_contract_error") or "")

    now = _now_iso()
    with closing(store._connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            source_version_digest = _day_source_version_digest(
                conn, source_namespace=source_namespace, active_date=active_date
            )
            if not node_contract_error and has_completed_direct_links_batch(
                conn,
                source_namespace=source_namespace,
                active_date=active_date,
                source_version_digest=source_version_digest,
                prompt_version=prompt_version,
            ):
                conn.rollback()
                return {
                    "stage": prompt_version,
                    "status": "cached",
                    "deterministic_link_count": 0,
                    "direct_link_count": 0,
                    "conflicts": [],
                    "dropped_links": dropped_links,
                }

            by_triple, by_node_id, active_day_nodes = _load_day_node_lookup(
                conn, source_namespace=source_namespace, active_date=active_date
            )

            det_count = 0
            direct_count = 0
            chased_tails: list[dict[str, Any]] = []
            conflicts: list[dict[str, Any]] = []
            judgments_records: list[dict[str, Any]] = []
            linked_targets: set[str] = set()

            det_matches, graph = find_deterministic_entity_links(
                conn,
                source,
                active_date=active_date,
                source_namespace=source_namespace,
            )
            det_appended: set[str] = set()
            for match in det_matches:
                target_id = str(match["target_node_id"])
                matched_id = str(match["matched_node_id"])
                expected_tail_id = str(match["expected_tail_id"])
                proof_digest = _digest(
                    {
                        "mode": "deterministic_entity_id",
                        "active_date": active_date,
                        "source_version_digest": source_version_digest,
                        "target": target_id,
                        "matched": matched_id,
                        "entity_kind": match["entity_kind"],
                        "entity_id": match["entity_id"],
                    }
                )
                packet_digest = _digest(
                    {
                        "kind": "formal_day_nodes_deterministic",
                        "active_date": active_date,
                        "source_version_digest": source_version_digest,
                        "target": target_id,
                        "matched": matched_id,
                    }
                )
                basis = f"确定性工具回执实体一致（{match['tool_family']}:{match['entity_kind']}={match['entity_id']}）"
                link_id: str | None = None
                outcome = "continue"
                try:
                    res = attach_node_link(
                        conn,
                        source_namespace=source_namespace,
                        active_date=active_date,
                        matched_node_id=matched_id,
                        expected_tail_id=expected_tail_id,
                        target_node_id=target_id,
                        confidence=1.0,
                        reason_codes=["deterministic_entity_id"],
                        basis=basis,
                        proof_digest=proof_digest,
                        batch_appended_nodes=det_appended,
                        graph=graph,
                        now=now,
                    )
                    link_id = str(res["link_id"])
                    linked_targets.add(target_id)
                    if res["status"] == "attached":
                        det_count += 1
                        det_appended.add(target_id)
                        if res["chased_from_tail"]:
                            chased_tails.append(
                                {
                                    "target_node_id": target_id,
                                    "from_tail": res["chased_from_tail"],
                                    "to_tail": res["prev_node_id"],
                                }
                            )
                except ValueError as exc:
                    outcome = "conflict"
                    conflicts.append({"target_node_id": target_id, "reason": str(exc)})
                _insert_durable_judgment(
                    conn,
                    source_namespace=source_namespace,
                    active_date=active_date,
                    prompt_version=prompt_version,
                    target_node_id=target_id,
                    candidate_root_id=str(match["candidate_root_id"]),
                    matched_node_id=matched_id,
                    expected_tail_id=expected_tail_id,
                    source_version_digest=source_version_digest,
                    outcome=outcome,
                    confidence=1.0,
                    reason_codes=["deterministic_entity_id"],
                    basis=basis,
                    packet_digest=packet_digest,
                    link_id=link_id,
                    now=now,
                )
                judgments_records.append(
                    {
                        "matched_node_id": matched_id,
                        "target_node_id": target_id,
                        "outcome": outcome,
                        "confidence": 1.0,
                        "reason_codes": ["deterministic_entity_id"],
                        "basis": basis,
                    }
                )

            if enable_direct_links and raw_proposals:
                sorted_proposals = sorted(
                    raw_proposals,
                    key=lambda item: (
                        str(item.get("target_reported_at") or ""),
                        str(item.get("target_local_id") or ""),
                    ),
                )
                appended_by_chain_matter: dict[tuple[str, str], set[str]] = defaultdict(set)
                last_ts_by_chain_matter: dict[tuple[str, str], str] = {}

                for prop in sorted_proposals:
                    target_key = (
                        str(prop.get("target_batch_source_digest") or ""),
                        str(prop.get("target_box_id") or ""),
                        str(prop.get("target_local_id") or ""),
                    )
                    target_row = by_triple.get(target_key)
                    if target_row is None:
                        conflicts.append({"target_local_id": target_key[2], "reason": "missing_target_node"})
                        continue
                    target_id = target_row["id"]
                    if target_id in linked_targets or target_id in graph.prev_by_child:
                        continue

                    ref_kind = str(prop.get("ref_kind") or "")
                    matched_id = ""
                    if ref_kind in {"historical", "prior_day"}:
                        matched_id = str(prop.get("matched_node_id") or "")
                    elif ref_kind == "same_run_box_node":
                        matched_key = (
                            str(prop.get("matched_batch_source_digest") or ""),
                            str(prop.get("matched_box_id") or ""),
                            str(prop.get("matched_local_id") or ""),
                        )
                        matched_row = by_triple.get(matched_key)
                        if matched_row is not None:
                            matched_id = matched_row["id"]

                    if not matched_id or matched_id not in graph.nodes:
                        conflicts.append({"target_node_id": target_id, "reason": "missing_active_node"})
                        continue

                    root_id = graph.root(matched_id)
                    chain_matter_key = (root_id, _norm_matter(target_row["matter"]))
                    prior_ts = last_ts_by_chain_matter.get(chain_matter_key)
                    if prior_ts and instant(prior_ts) >= instant(target_row["reported_at"]):
                        conflicts.append({"target_node_id": target_id, "reason": "non_monotonic_same_matter"})
                        continue

                    basis = str(prop.get("basis") or "").strip()
                    confidence = float(prop.get("confidence") or 0.0)
                    proof_digest = _digest(
                        {
                            "mode": prompt_version,
                            "active_date": active_date,
                            "day_authority_digest": day_authority_digest,
                            "source_version_digest": source_version_digest,
                            "target_node_id": target_id,
                            "matched_node_id": matched_id,
                            "basis": basis,
                            "node_snapshot": prop.get("node_snapshot") or {},
                        }
                    )
                    packet_digest = _digest(
                        {
                            "kind": "formal_day_nodes_direct",
                            "active_date": active_date,
                            "source_version_digest": source_version_digest,
                            "target_node_id": target_id,
                            "matched_node_id": matched_id,
                        }
                    )
                    link_id = None
                    outcome = "continue"
                    try:
                        res = attach_node_link(
                            conn,
                            source_namespace=source_namespace,
                            active_date=active_date,
                            matched_node_id=matched_id,
                            expected_tail_id=matched_id,
                            target_node_id=target_id,
                            confidence=confidence,
                            reason_codes=["direct_day_nodes"],
                            basis=basis,
                            proof_digest=proof_digest,
                            batch_appended_nodes=appended_by_chain_matter.get(chain_matter_key, ()),
                            graph=graph,
                            now=now,
                        )
                        link_id = str(res["link_id"])
                        linked_targets.add(target_id)
                        if res["status"] == "attached":
                            direct_count += 1
                            appended_by_chain_matter[chain_matter_key].add(target_id)
                            last_ts_by_chain_matter[chain_matter_key] = target_row["reported_at"]
                            if res["chased_from_tail"]:
                                chased_tails.append(
                                    {
                                        "target_node_id": target_id,
                                        "from_tail": res["chased_from_tail"],
                                        "to_tail": res["prev_node_id"],
                                    }
                                )
                    except ValueError as exc:
                        outcome = "conflict"
                        conflicts.append({"target_node_id": target_id, "reason": str(exc)})

                    _insert_durable_judgment(
                        conn,
                        source_namespace=source_namespace,
                        active_date=active_date,
                        prompt_version=prompt_version,
                        target_node_id=target_id,
                        candidate_root_id=root_id,
                        matched_node_id=matched_id,
                        expected_tail_id=matched_id,
                        source_version_digest=source_version_digest,
                        outcome=outcome,
                        confidence=confidence,
                        reason_codes=["direct_day_nodes"],
                        basis=basis,
                        packet_digest=packet_digest,
                        link_id=link_id,
                        now=now,
                    )
                    judgments_records.append(
                        {
                            "matched_node_id": matched_id,
                            "target_node_id": target_id,
                            "outcome": outcome,
                            "confidence": confidence,
                            "reason_codes": ["direct_day_nodes"],
                            "basis": basis,
                        }
                    )

            uncertain_node_ids = []
            for spec in uncertain_specs:
                urow = by_triple.get(
                    (
                        str(spec.get("batch_source_digest") or ""),
                        str(spec.get("box_id") or ""),
                        str(spec.get("local_id") or ""),
                    )
                )
                if urow is not None and urow["id"] not in linked_targets:
                    uncertain_node_ids.append(urow["id"])

            if not node_contract_error:
                input_digest = _digest([day_authority_digest, source_version_digest, prompt_version])
                _write_day_completed_batch(
                    conn,
                    source_namespace=source_namespace,
                    active_date=active_date,
                    prompt_version=prompt_version,
                    source_version_digest=source_version_digest,
                    input_digest=input_digest,
                    pair_count=len(judgments_records),
                    accepted_count=det_count + direct_count,
                    judgments_records=judgments_records,
                    chased_tails=chased_tails,
                    conflicts=conflicts,
                    now=now,
                    status="empty" if active_day_nodes == 0 else "completed",
                    extra_diagnostics={
                        "day_authority_digest": day_authority_digest,
                        "deterministic_link_count": det_count,
                        "direct_link_count": direct_count,
                        "uncertain_node_ids": uncertain_node_ids,
                        "dropped_links": dropped_links,
                    },
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    return {
        "stage": prompt_version,
        "status": "ok" if not node_contract_error else "contract_error",
        "deterministic_link_count": det_count,
        "direct_link_count": direct_count,
        "uncertain_node_ids": uncertain_node_ids,
        "conflicts": conflicts,
        "dropped_links": dropped_links,
        "active_day_nodes": active_day_nodes,
    }


def recover_pending_day_node_links(
    store: Any,
    *,
    source: Any,
    source_namespace: str,
    active_date: str,
    day_authority_digest: str,
    directory: str | Path,
    enable_direct_links: bool = True,
) -> dict[str, Any] | None:
    """Finish direct/deterministic node linking after a crash right after _commit_encoding."""
    path = snapshot_path_for_day(
        directory,
        active_date=active_date,
        source_namespace=source_namespace,
        day_authority_digest=day_authority_digest,
    )
    snap = _read_matching_snapshot(
        path,
        active_date=active_date,
        source_namespace=source_namespace,
        day_authority_digest=day_authority_digest,
    )
    if snap is None or not isinstance(snap.get("pending_plan"), dict):
        return None
    pending_plan = snap["pending_plan"]
    if pending_plan.get("node_contract_error"):
        return None
    prompt_version = str(pending_plan.get("prompt_version") or DAY_NODES_DIRECT_PROMPT_VERSION)
    with closing(store._connect()) as conn:
        source_version_digest = _day_source_version_digest(
            conn, source_namespace=source_namespace, active_date=active_date
        )
        if has_completed_direct_links_batch(
            conn,
            source_namespace=source_namespace,
            active_date=active_date,
            source_version_digest=source_version_digest,
            prompt_version=prompt_version,
        ):
            return None
    return commit_day_node_links(
        store,
        source=source,
        source_namespace=source_namespace,
        active_date=active_date,
        day_authority_digest=day_authority_digest,
        pending_plan=pending_plan,
        enable_direct_links=enable_direct_links,
    )


__all__ = [
    "commit_day_node_links",
    "has_completed_direct_links_batch",
    "load_committed_day_nodes",
    "load_day_nodes_pending_plan",
    "load_or_freeze_day_nodes_snapshot",
    "recover_pending_day_node_links",
    "save_day_nodes_pending_plan",
    "snapshot_path_for_day",
]
