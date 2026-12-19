"""Linear chronological event-node chains on Schema v17 parallel tables."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from typing import Iterable, Sequence

from .day_settlement import MIN_CONTINUATION_CONFIDENCE
from .day_settlement_lineage import effective_event_status_sql
from .source_time import instant


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _stable_id(prefix: str, *parts: object) -> str:
    body = "\0".join(str(part) for part in parts)
    return f"{prefix}_{hashlib.sha256(body.encode('utf-8')).hexdigest()[:24]}"


def effective_node_link_status_sql(alias: str = "l") -> str:
    """Resolve current status of an episode_node_links row from its append-only log."""
    return (
        f"COALESCE((SELECT sl.status FROM episode_node_link_status_log sl "
        f"WHERE sl.link_id={alias}.id ORDER BY sl.created_at DESC, sl.id DESC LIMIT 1), "
        f"'active')"
    )


class EpisodeNodeGraph:
    """In-memory linear projection of active episode nodes and active node links."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        *,
        source_namespace: str = "mainline",
        up_to_date: str | None = None,
    ) -> None:
        connection.row_factory = sqlite3.Row
        self.source_namespace = source_namespace
        node_clause = (
            "n.source_namespace=? AND " + effective_event_status_sql("e") + "='active'"
        )
        params: list[object] = [source_namespace]
        if up_to_date is not None:
            node_clause += " AND n.active_date<=?"
            params.append(up_to_date)
        rows = connection.execute(
            "SELECT n.* FROM episode_nodes n "
            "JOIN events e ON e.id = n.event_id "
            f"WHERE {node_clause} ORDER BY n.reported_at, n.id",
            tuple(params),
        ).fetchall()
        self.nodes: dict[str, dict] = {}
        for row in rows:
            item = dict(row)
            item["anchors"] = json.loads(item.pop("anchors_json"))
            self.nodes[item["id"]] = item

        link_rows = connection.execute(
            "SELECT l.* FROM episode_node_links l "
            f"WHERE l.source_namespace=? AND {effective_node_link_status_sql('l')}='active' "
            "ORDER BY l.created_at, l.id",
            (source_namespace,),
        ).fetchall()
        self.next_by_prev: dict[str, str] = {}
        self.prev_by_child: dict[str, str] = {}
        self.link_by_child: dict[str, dict] = {}
        for row in link_rows:
            prev_id = str(row["prev_node_id"])
            child_id = str(row["child_node_id"])
            if prev_id not in self.nodes or child_id not in self.nodes:
                continue
            item = dict(row)
            item["reason_codes"] = json.loads(item["reason_codes_json"])
            self.next_by_prev[prev_id] = child_id
            self.prev_by_child[child_id] = prev_id
            self.link_by_child[child_id] = item

    def walk(self, node_id: str, *, after: bool = True) -> list[str]:
        if node_id not in self.nodes:
            raise KeyError(node_id)
        step = self.next_by_prev if after else self.prev_by_child
        chain = [node_id]
        seen = {node_id}
        while chain[-1] in step:
            nxt = step[chain[-1]]
            if nxt in seen:
                raise ValueError("cycle")
            seen.add(nxt)
            chain.append(nxt)
        return chain

    def history(self, node_id: str) -> list[str]:
        return list(reversed(self.walk(node_id, after=False))) + self.walk(node_id, after=True)[1:]

    def root(self, node_id: str) -> str:
        return self.walk(node_id, after=False)[-1]

    def tail(self, node_id: str) -> str:
        return self.walk(node_id, after=True)[-1]

    def record_edge(self, row: dict) -> None:
        prev_id = str(row["prev_node_id"])
        child_id = str(row["child_node_id"])
        self.next_by_prev[prev_id] = child_id
        self.prev_by_child[child_id] = prev_id
        self.link_by_child[child_id] = row


def attach_node_link(
    connection: sqlite3.Connection,
    *,
    source_namespace: str,
    active_date: str,
    matched_node_id: str,
    expected_tail_id: str,
    target_node_id: str,
    confidence: float,
    reason_codes: Sequence[str],
    basis: str,
    proof_digest: str,
    batch_appended_nodes: Iterable[str] = (),
    graph: EpisodeNodeGraph | None = None,
    now: str | None = None,
) -> dict:
    """Attach one linear continuation link, chasing same-batch tail advances cleanly."""
    if not isinstance(confidence, (int, float)) or isinstance(confidence, bool):
        raise ValueError("invalid_confidence")
    conf_value = float(confidence)
    if conf_value < MIN_CONTINUATION_CONFIDENCE or conf_value > 1.0:
        raise ValueError("low_confidence")
    proof = str(proof_digest or "").strip()
    if not proof:
        raise ValueError("missing_proof")

    active_graph = graph or EpisodeNodeGraph(connection, source_namespace=source_namespace)
    nodes = active_graph.nodes
    if matched_node_id not in nodes or expected_tail_id not in nodes or target_node_id not in nodes:
        raise ValueError("missing_active_node")

    existing = active_graph.link_by_child.get(target_node_id)
    if existing is not None:
        if (
            existing["matched_node_id"] == matched_node_id
            and existing["proof_digest"] == proof
            and (
                existing["prev_node_id"] == expected_tail_id
                or existing["prev_node_id"] in set(batch_appended_nodes)
            )
        ):
            return {
                "status": "already_linked",
                "link_id": existing["id"],
                "prev_node_id": existing["prev_node_id"],
                "child_node_id": target_node_id,
                "chased_from_tail": "",
            }
        raise ValueError("stale_tail")

    if target_node_id in active_graph.next_by_prev:
        raise ValueError("target_in_use")

    current_tail = active_graph.tail(matched_node_id)
    chased_set = set(batch_appended_nodes)
    chased_from_tail = ""
    if current_tail == expected_tail_id:
        prev_node_id = expected_tail_id
    elif (
        current_tail in chased_set
        and active_graph.root(current_tail) == active_graph.root(expected_tail_id)
    ):
        prev_node_id = current_tail
        chased_from_tail = expected_tail_id
    else:
        raise ValueError("stale_tail")

    if prev_node_id in active_graph.next_by_prev:
        raise ValueError("stale_tail")

    prev_node = nodes[prev_node_id]
    target_node = nodes[target_node_id]
    if (
        prev_node["event_id"] == target_node["event_id"]
        or instant(prev_node["reported_at"]) >= instant(target_node["reported_at"])
    ):
        raise ValueError("invalid_order")

    created_at = now or _now_iso()
    reason_json = json.dumps(list(reason_codes), ensure_ascii=False, separators=(",", ":"))
    link_id = _stable_id("enl", source_namespace, prev_node_id, target_node_id, proof)
    same_id_row = connection.execute(
        "SELECT id, prev_node_id, child_node_id, matched_node_id, proof_digest "
        "FROM episode_node_links WHERE id=?",
        (link_id,),
    ).fetchone()
    if same_id_row is not None:
        return {
            "status": "already_linked",
            "link_id": str(same_id_row["id"]),
            "prev_node_id": str(same_id_row["prev_node_id"]),
            "child_node_id": str(same_id_row["child_node_id"]),
            "chased_from_tail": chased_from_tail,
        }

    connection.execute(
        "INSERT INTO episode_node_links "
        "(id, source_namespace, active_date, prev_node_id, child_node_id, matched_node_id, "
        "confidence, reason_codes_json, basis, proof_digest, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            link_id,
            source_namespace,
            active_date,
            prev_node_id,
            target_node_id,
            matched_node_id,
            conf_value,
            reason_json,
            str(basis or ""),
            proof,
            created_at,
        ),
    )
    active_graph.record_edge(
        {
            "id": link_id,
            "source_namespace": source_namespace,
            "active_date": active_date,
            "prev_node_id": prev_node_id,
            "child_node_id": target_node_id,
            "matched_node_id": matched_node_id,
            "confidence": conf_value,
            "reason_codes": list(reason_codes),
            "reason_codes_json": reason_json,
            "basis": str(basis or ""),
            "proof_digest": proof,
            "created_at": created_at,
        }
    )
    return {
        "status": "attached",
        "link_id": link_id,
        "prev_node_id": prev_node_id,
        "child_node_id": target_node_id,
        "chased_from_tail": chased_from_tail,
    }


def retract_node_link(
    connection: sqlite3.Connection,
    *,
    link_id: str,
    reason_code: str,
    source_key: str,
    status: str = "retracted",
    now: str | None = None,
) -> str:
    """Append an idempotent retraction/supersession status for an episode node link."""
    if status not in ("retracted", "superseded"):
        raise ValueError("invalid_node_link_status")
    exists = connection.execute(
        "SELECT 1 FROM episode_node_links WHERE id=?",
        (link_id,),
    ).fetchone()
    if exists is None:
        raise ValueError("missing_episode_node_link")
    existing = connection.execute(
        "SELECT id, status, reason_code FROM episode_node_link_status_log "
        "WHERE link_id=? AND source_key=?",
        (link_id, source_key),
    ).fetchone()
    if existing is not None:
        if str(existing["status"]) != status or str(existing["reason_code"]) != reason_code:
            raise ValueError("node_link_status_conflict")
        return str(existing["id"])
    status_id = _stable_id("enls", link_id, source_key)
    connection.execute(
        "INSERT INTO episode_node_link_status_log "
        "(id, link_id, status, reason_code, source_key, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (status_id, link_id, status, reason_code, source_key, now or _now_iso()),
    )
    return status_id
