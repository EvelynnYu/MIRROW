"""Dedicated whole-day episode-node extraction linked with open loops and recent chain tails."""
from __future__ import annotations

from contextlib import closing
from dataclasses import replace
from datetime import date, timedelta
import json
import logging
import os
from pathlib import Path
import sqlite3
from typing import Any, Sequence

from .encoding import EncodingContractError
from .episode_node_chains import EpisodeNodeGraph
from .formal_box_nodes import (
    VALID_ACTORS,
    VALID_PHASES,
    build_box_node_proposal,
    extract_box_nodes,
    node_schema,
    verify_node_sources,
)
from .formal_box_sanitize import decode_json_object
from .formal_box_summary import span_label, summary_paragraphs
from .source_time import instant

log = logging.getLogger(__name__)

_TERMINAL_PHASES = frozenset({"取消", "结束"})
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})

DAY_NODES_V2_ENV = "MIRROW_MEMORY_V2_DAY_NODES_V2"
DAY_NODES_DIRECT_LINKS_ENV = "MIRROW_MEMORY_V2_DAY_NODES_DIRECT_LINKS"
DAY_NODES_DIRECT_PROMPT_VERSION = "formal-day-nodes-direct-v1"
_CONTINUES_STATUSES = ("new", "continue", "uncertain")

DAY_NODES_GUIDANCE = """你正在站在整天回顾的视角，梳理今天值得跨时段、跨天追踪进展的事件节点（episode nodes）。
你会看到：
1. active_open_loops：K 当前挂在心上的未了结事项；
2. recent_chain_tails：近期已建立的事件链最近进展（严禁捏造联系，仅作事项命名参考）；
3. boxes：今天全部正式事件盒（包含 topic、time_range、summary，以及带精确编号 part_ref 的本盒对话/回执片段 parts）。

一、准入白名单（只记录确实需要跨时间追踪的事）
1. 明确跨天或待执行的具体计划、约定、购买或待办事项；
2. 持续多轮或跨天推进中的项目、创作、学习、维修或购置事项；
3. 持续性的身体状况、生理期、健康异常或宠物状态；
4. 对已有约定、active_open_loops 挂念或 recent_chain_tails 既有事项的明确开启、推进、改期、取消、结束或事实更正；
5. K 实际改变外部状态且具有跨时持续追踪价值、影响后续决定或更改既有事实状态的工具执行回执（如跨天日程／预约、实际下单支付、创建或更新正式挂念、真实财务记账）；若当日取消或更正承接了已有事件链或挂念，即使原定今晚也应保留该结果。

二、明确排除（留在事件盒摘要即可，不要建成事件节点）
- 随口玩梗、哄人打趣或戏言（例如随口玩笑）；
- 当晚生效且次日即失去追踪价值的例行查看、睡前／洗漱提醒、电脑定时休眠唤醒，以及日常打趣或玩笑性质的“玩笑记账”（留在事件盒摘要即可）；
- 例行睡前报备或起床问候（如“困了直接睡”）、日常三餐；
- 单次看视频或玩一局游戏（除非形成明确持续追更或后续约定）；
- 无实质新进展的例行查看、手环常规读数、社交平台零新增刷新、纯情绪感叹。
- 宁缺毋滥：安静的一天或绝大多数日常盒不需要建任何节点，只输出真正命中白名单的盒子，没有则直接返回 {"boxes": []}。

三、输出规范
- 若某个事件回应了 active_open_loops 或 recent_chain_tails 中的既有事项，matter 尽量沿用或清晰对应原有简短名词。
- actor：实际当事主体（human / k / other）；phase：计划 / 开始 / 进展 / 取消 / 结束 / 更正 / 回顾。
- refs：必填，从该盒 parts 中挑出当事人自己表述或执行回执的精确 part_ref（如 ["s1:p1"]）；context_refs：读懂该句必需的同盒前文 part_ref，不需要填 []。
- 只输出合法 JSON，格式：{"boxes": [{"box_id": "...", "nodes": [...]}]}，不附解释。"""


def day_nodes_step_enabled() -> bool:
    raw = os.environ.get("MIRROW_MEMORY_V2_DAY_NODES_STEP", "").strip().casefold()
    if not raw:
        return True
    return raw not in _FALSE_VALUES


def day_nodes_v2_enabled() -> bool:
    """Whole-day lightweight v2 node + direct-link step; defaults ON unless explicitly disabled."""
    raw = os.environ.get(DAY_NODES_V2_ENV, "").strip().casefold()
    if not raw:
        return True
    return raw not in _FALSE_VALUES


def day_nodes_direct_links_enabled() -> bool:
    """Allow parsed direct links in day_nodes:v2 to attach in the post-commit link step."""
    raw = os.environ.get(DAY_NODES_DIRECT_LINKS_ENV, "").strip().casefold()
    if not raw:
        return True
    return raw not in _FALSE_VALUES


DAY_NODES_V2_GUIDANCE = """你正在站在整天回顾的视角，梳理今天值得跨时段、跨天追踪进展的事件节点（episode nodes），并在确凿时直接接上已有事件链。
你会看到：
1. active_open_loops：K 当前挂在心上的未了结事项；
2. recent_chain_tails：近期与高相关历史事件链尾节点（含 tail_node_id、matter、phase、latest_summary；严禁编造未出现的 ID）；
3. prior_day_nodes：同日已先提交批次中的事件节点（若有）；
4. boxes：今天全部正式事件盒的轻量视图（含 box_id、topic、time_range、category、summary、keywords、behavior_evidence、corrections，以及精简对照 turns）。

一、准入白名单（只记录确实需要跨时间追踪的事）
1. 明确跨天或待执行的具体计划、约定、购买或待办事项；
2. 持续多轮或跨天推进中的项目、创作、学习、维修或购置事项；
3. 持续性的身体状况、生理期、健康异常或宠物状态；
4. 对已有约定、active_open_loops 挂念或 recent_chain_tails 既有事项的明确开启、推进、改期、取消、结束或事实更正；
5. K 实际改变外部状态且具有跨时持续追踪价值、影响后续决定或更改既有事实状态的工具执行回执（如跨天日程／预约、实际下单支付、创建或更新正式挂念、真实财务记账）；若当日取消或更正承接了已有事件链或挂念，即使原定今晚也应保留该结果。

二、明确排除（留在事件盒摘要即可，不要建成事件节点）
- 随口玩梗、哄人打趣或戏言（例如随口玩笑）；
- 当晚生效且次日即失去追踪价值的例行查看、睡前／洗漱提醒、电脑定时休眠唤醒，以及日常打趣或玩笑性质的“玩笑记账”（留在事件盒摘要即可）；
- 例行睡前报备或起床问候（如“困了直接睡”）、日常三餐；
- 单次看视频或玩一局游戏（除非形成明确持续追更或后续约定）；
- 无实质新进展的例行查看、手环常规读数、社交平台零新增刷新、纯情绪感叹。
- 宁缺毋滥：安静的一天或绝大多数日常盒不需要建任何节点，只输出真正命中白名单的盒子，没有则直接返回 {"boxes": []}。

三、证据定位与一步直连规范
- actor：实际当事主体（human / k / other）；phase：计划 / 开始 / 进展 / 取消 / 结束 / 更正 / 回顾；matter 用简短具体名词。
- evidence_refs：若本盒只涉及单一事项与单一方主要发言可填 []；若同盒含多个节点、多方对话、转述或需要指定语句，必须从该盒 turns / behavior_evidence / corrections 填入精确 ref（如 ["s2"] 或 ["s1:p2"]）。context_refs 填理解本节点必需的同盒前文 ref，不需要填 []。
- 同一盒内“计划→取消”或玩笑更正，优先输出带双侧证据的终态／更正节点，不在同盒内部建连边。
- 跨时间直接连边：
  - continues_status = "new"：独立新事，continues_ref=""，link_basis=""，link_confidence=0.0；
  - continues_status = "continue"：明确接续同一具体事项／约定／持续项目（不得仅因日常话题相似强行连边）：continues_ref 填 recent_chain_tails / prior_day_nodes 中的精确 tail_node_id / node_id，或同批更早不同盒的节点 "<earlier_box_id>#<1-based-index>"；link_basis 写清具体事实依据；link_confidence 仅明确指向同一件事时给 >= 0.85；
  - continues_status = "uncertain"：疑似与过往某事有关但超过窗口或证据不足以确认，continues_ref=""，link_basis 简要说明疑问点，link_confidence=0.0。
- 只输出合法 JSON，格式：{"boxes": [{"box_id": "...", "nodes": [...]}]}，不附解释。"""


def day_nodes_v2_schema() -> dict:
    """Strict schema for lightweight whole-day v2 node extraction and direct linking."""
    ref_list = {"type": "array", "items": {"type": "string"}}
    node_item = {
        "type": "object",
        "properties": {
            "actor": {"type": "string", "enum": list(VALID_ACTORS)},
            "matter": {"type": "string", "minLength": 1},
            "phase": {"type": "string", "enum": list(VALID_PHASES)},
            "evidence_refs": ref_list,
            "context_refs": ref_list,
            "continues_status": {"type": "string", "enum": list(_CONTINUES_STATUSES)},
            "continues_ref": {"type": "string"},
            "link_basis": {"type": "string"},
            "link_confidence": {"type": "number"},
        },
        "required": [
            "actor",
            "matter",
            "phase",
            "evidence_refs",
            "context_refs",
            "continues_status",
            "continues_ref",
            "link_basis",
            "link_confidence",
        ],
        "additionalProperties": False,
    }
    box_item = {
        "type": "object",
        "properties": {
            "box_id": {"type": "string", "minLength": 1},
            "nodes": {"type": "array", "items": node_item},
        },
        "required": ["box_id", "nodes"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {"boxes": {"type": "array", "items": box_item}},
        "required": ["boxes"],
        "additionalProperties": False,
    }


def day_nodes_schema() -> dict:
    """Strict schema for the dedicated whole-day episode-node extraction call."""
    box_item = {
        "type": "object",
        "properties": {
            "box_id": {"type": "string", "minLength": 1},
            "nodes": node_schema(),
        },
        "required": ["box_id", "nodes"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "boxes": {"type": "array", "items": box_item},
        },
        "required": ["boxes"],
        "additionalProperties": False,
    }


def _speaker_tag(row: Any) -> str:
    role = str(getattr(row, "role", "") or "").strip()
    if role == "user":
        return "human"
    if role == "assistant":
        return "k"
    et = str(getattr(row, "event_type", "") or "").strip()
    return f"event:{et}" if et else "event"


def _clip_snippet(text: str, limit: int = 320) -> str:
    clean = str(text or "").strip()
    if limit <= 0 or len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)].rstrip() + "…"


def load_active_open_loops(*, limit: int = 20) -> list[dict[str, str]]:
    """Read active open loops without waking snoozed items or mutating state."""
    try:
        from open_loops import get_open_loop_store

        items = get_open_loop_store().list_for_context()
    except Exception as exc:
        log.info("Active open loops unavailable for day_nodes (%s)", type(exc).__name__)
        return []
    result: list[dict[str, str]] = []
    for item in items:
        if str(item.get("status") or "") != "active":
            continue
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        result.append(
            {
                "content": _clip_snippet(content, 200),
                "lifecycle": str(item.get("lifecycle_state") or "active"),
            }
        )
        if len(result) >= limit:
            break
    return result


def load_recent_chain_tails(
    store: Any,
    *,
    active_date: str,
    source_namespace: str = "mainline",
    days: int = 30,
    limit: int = 40,
) -> list[dict[str, Any]]:
    """Read chain tails strictly older than active_date to preserve temporal causality."""
    db_path = getattr(store, "db_path", None)
    if db_path is None:
        return []
    path = Path(db_path)
    if not path.is_file():
        return []
    try:
        day_obj = date.fromisoformat(active_date)
    except ValueError:
        return []
    prev_day = (day_obj - timedelta(days=1)).isoformat()
    win_start = (day_obj - timedelta(days=max(1, int(days)))).isoformat()
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=15)) as conn:
            conn.row_factory = sqlite3.Row
            tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "episode_nodes" not in tables or "episode_node_links" not in tables:
                return []
            if conn.execute("SELECT 1 FROM episode_nodes WHERE source_namespace=? LIMIT 1", (source_namespace,)).fetchone() is None:
                return []
            graph = EpisodeNodeGraph(conn, source_namespace=source_namespace, up_to_date=prev_day)
    except Exception as exc:
        log.info("Recent chain tails unavailable for day_nodes (%s)", type(exc).__name__)
        return []

    candidates: list[tuple[int, int, str, dict[str, Any]]] = []
    for nid in graph.nodes:
        if nid in graph.prev_by_child:
            continue
        chain = graph.walk(nid, after=True)
        tail = graph.nodes[chain[-1]]
        tail_date = str(tail.get("active_date") or "")
        if not tail_date or tail_date < win_start or tail_date >= active_date:
            continue
        phase = str(tail.get("phase") or "").strip()
        is_open = 1 if phase not in _TERMINAL_PHASES else 0
        is_multi = 1 if len(chain) >= 2 else 0
        candidates.append(
            (
                is_open,
                is_multi,
                str(tail.get("reported_at") or tail_date),
                {
                    "actor": str(tail.get("actor") or ""),
                    "matter": str(tail.get("matter") or ""),
                    "phase": phase,
                    "active_date": tail_date,
                    "chain_length": len(chain),
                },
            )
        )
    candidates.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    return [item[3] for item in candidates[:limit]]


def _score_long_tail_candidates(scorer: Any, day_text: str, cand_texts: Sequence[str]) -> list[float]:
    if not cand_texts or not day_text or scorer is None:
        return [0.0 for _ in cand_texts]
    if hasattr(scorer, "score_cached"):
        return [float(v) for v in scorer.score_cached(day_text, list(cand_texts), persist=True)]
    if hasattr(scorer, "score_dialogue"):
        return [float(v) for v in scorer.score_dialogue(day_text, list(cand_texts))]
    if hasattr(scorer, "score"):
        return [float(v) for v in scorer.score(day_text, list(cand_texts))]
    return [0.0 for _ in cand_texts]


def load_recent_chain_tails_v2(
    store: Any,
    *,
    active_date: str,
    source: Any = None,
    source_namespace: str = "mainline",
    days: int = 60,
    limit: int = 60,
    day_texts: Sequence[str] = (),
    semantic_scorer: Any = None,
    long_tail_limit: int = 10,
) -> list[dict[str, Any]]:
    """Load causally verified chain tails (within window + bounded older high-relevance matches)."""
    db_path = getattr(store, "db_path", None)
    if db_path is None:
        return []
    path = Path(db_path)
    if not path.is_file():
        return []
    try:
        day_obj = date.fromisoformat(active_date)
    except ValueError:
        return []
    prev_day = (day_obj - timedelta(days=1)).isoformat()
    win_start = (day_obj - timedelta(days=max(1, int(days)))).isoformat()
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=15)) as conn:
            conn.row_factory = sqlite3.Row
            tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "episode_nodes" not in tables or "episode_node_links" not in tables:
                return []
            if conn.execute("SELECT 1 FROM episode_nodes WHERE source_namespace=? LIMIT 1", (source_namespace,)).fetchone() is None:
                return []
            graph = EpisodeNodeGraph(conn, source_namespace=source_namespace, up_to_date=prev_day)
            if not graph.nodes:
                return []
            tail_event_ids: list[str] = []
            chains: list[list[str]] = []
            for nid in graph.nodes:
                if nid in graph.prev_by_child:
                    continue
                chain = graph.walk(nid, after=True)
                chains.append(chain)
                tail_event_ids.append(str(graph.nodes[chain[-1]].get("event_id") or ""))
            summary_by_event: dict[str, str] = {}
            unique_eids = tuple(dict.fromkeys(eid for eid in tail_event_ids if eid))
            for idx in range(0, len(unique_eids), 500):
                chunk = unique_eids[idx : idx + 500]
                placeholders = ",".join("?" for _ in chunk)
                for row in conn.execute(
                    f"SELECT id, summary FROM events WHERE id IN ({placeholders})",
                    chunk,
                ).fetchall():
                    summary_by_event[str(row["id"])] = str(row["summary"] or "")
    except Exception as exc:
        log.info("Recent chain tails v2 unavailable for day_nodes (%s)", type(exc).__name__)
        return []

    messages_by_id: dict[str, Any] = {}
    reader = getattr(source, "read_message_ids", None)
    if reader is None and getattr(source, "chat", None) is not None:
        reader = getattr(source.chat, "read_message_ids", None)
    if reader is not None:
        all_mids = tuple(
            dict.fromkeys(
                str(anchor["message_id"])
                for chain in chains
                for nid in chain
                for anchor in (graph.nodes[nid].get("anchors") or ())
                if anchor.get("message_id")
            )
        )
        for idx in range(0, len(all_mids), 500):
            chunk = all_mids[idx : idx + 500]
            try:
                for msg in reader(chunk):
                    messages_by_id[msg.message_id] = msg
            except Exception as exc:
                log.info("Source verification fallback for tail loader (%s)", type(exc).__name__)
                messages_by_id = {}
                break

    in_window: list[tuple[int, int, str, dict[str, Any]]] = []
    older_open: list[tuple[str, dict[str, Any]]] = []
    for chain in chains:
        root_id = chain[0]
        tail_id = chain[-1]
        tail = graph.nodes[tail_id]
        tail_date = str(tail.get("active_date") or "")
        if not tail_date or tail_date >= active_date:
            continue
        if reader is not None and messages_by_id:
            if not verify_node_sources(tail.get("anchors") or (), messages_by_id):
                continue
        phase = str(tail.get("phase") or "").strip()
        is_open = 1 if phase not in _TERMINAL_PHASES else 0
        is_multi = 1 if len(chain) >= 2 else 0
        entry = {
            "tail_node_id": tail_id,
            "root_node_id": root_id,
            "actor": str(tail.get("actor") or ""),
            "matter": str(tail.get("matter") or ""),
            "phase": phase,
            "active_date": tail_date,
            "chain_length": len(chain),
            "latest_summary": _clip_snippet(summary_by_event.get(str(tail.get("event_id") or ""), ""), 80),
        }
        if tail_date >= win_start:
            in_window.append((is_open, is_multi, str(tail.get("reported_at") or tail_date), entry))
        elif is_open:
            older_open.append((str(tail.get("reported_at") or tail_date), entry))

    in_window.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    selected = [item[3] for item in in_window[:limit]]
    seen_tails = {item["tail_node_id"] for item in selected}

    if older_open and day_texts and long_tail_limit > 0:
        joined_day_text = "\n".join(str(t or "") for t in day_texts if t)
        cand_entries = [entry for _, entry in older_open if entry["tail_node_id"] not in seen_tails]
        cand_texts = [f"{entry['matter']} {entry['latest_summary']}".strip() for entry in cand_entries]
        scores = _score_long_tail_candidates(semantic_scorer, joined_day_text, cand_texts)
        scored_older: list[tuple[float, str, dict[str, Any]]] = []
        for idx, entry in enumerate(cand_entries):
            matter = entry["matter"]
            exact_hit = bool(len(matter) >= 2 and matter in joined_day_text)
            sim = float(scores[idx]) if idx < len(scores) else 0.0
            if exact_hit or sim >= 0.55:
                rank_score = max(sim, 1.0 if exact_hit else 0.0)
                scored_older.append((rank_score, older_open[idx][0], entry))
        scored_older.sort(key=lambda item: (item[0], item[1]), reverse=True)
        for _, _, entry in scored_older[:long_tail_limit]:
            if entry["tail_node_id"] not in seen_tails:
                seen_tails.add(entry["tail_node_id"])
                selected.append(entry)
    return selected


def build_day_box_entries(
    contributing_batches: Sequence[dict[str, Any]],
    *,
    total_batch_count: int,
) -> list[dict[str, Any]]:
    """Build day-unique compact box descriptors across all uncached batches in one active day."""
    entries: list[dict[str, Any]] = []
    for item in contributing_batches:
        batch_idx = int(item["batch_idx"])
        batch_source_digest = str(item["batch_source_digest"])
        rows = item["rows"]
        groups = item["groups"]
        events = item["events"]
        by_ref = {f"s{idx}": row for idx, row in enumerate(rows, 1)}
        msg_to_sref = {row.message_id: f"s{idx}" for idx, row in enumerate(rows, 1)}
        paragraphs_by_ref = {ref: summary_paragraphs(ref, row) for ref, row in by_ref.items()}
        event_by_box_id = {
            str(ev.attributes.get("formal_box_group_id") or ""): ev
            for ev in events
            if ev.attributes.get("formal_box_group_id")
        }
        for group in groups.get("boxes", ()):
            raw_box_id = str(group["box_id"])
            ev = event_by_box_id.get(raw_box_id)
            if ev is None:
                continue
            day_box_id = raw_box_id if total_batch_count <= 1 else f"batch{batch_idx}:{raw_box_id}"
            entries.append(
                {
                    "day_box_id": day_box_id,
                    "batch_idx": batch_idx,
                    "batch_source_digest": batch_source_digest,
                    "raw_box_id": raw_box_id,
                    "group": group,
                    "rows": rows,
                    "event": ev,
                    "by_ref": by_ref,
                    "msg_to_sref": msg_to_sref,
                    "paragraphs_by_ref": paragraphs_by_ref,
                }
            )
    return entries


def day_nodes_v2_messages(
    day_boxes: Sequence[dict[str, Any]],
    *,
    active_open_loops: Sequence[dict[str, Any]] = (),
    recent_chain_tails: Sequence[dict[str, Any]] = (),
    prior_day_nodes: Sequence[dict[str, Any]] = (),
    max_turn_snippet: int = 48,
    max_turns_per_box: int = 8,
) -> list[dict[str, str]]:
    """Build lightweight whole-day node/link prompt without repeating sentence parts."""
    boxes_payload: list[dict[str, Any]] = []
    for entry in day_boxes:
        group = entry["group"]
        ev = entry["event"]
        by_ref = entry["by_ref"]
        msg_to_sref = entry["msg_to_sref"]
        paragraphs_by_ref = entry["paragraphs_by_ref"]
        owned_set = set(group.get("owned_part_refs") or ())

        turns: list[dict[str, str]] = []
        for sref in group.get("source_refs") or ():
            row = by_ref.get(sref)
            if row is None:
                continue
            owned_chunks = [
                ptext
                for pref, ptext in paragraphs_by_ref.get(sref, {}).items()
                if pref in owned_set and str(ptext).strip()
            ]
            if not owned_chunks:
                continue
            turns.append(
                {
                    "ref": sref,
                    "speaker": _speaker_tag(row),
                    "snippet": _clip_snippet("".join(owned_chunks), max_turn_snippet),
                }
            )
            if len(turns) >= max_turns_per_box:
                break

        behavior_compact: list[dict[str, str]] = []
        for beh in ev.attributes.get("behavior_evidence") or ():
            if not isinstance(beh, dict):
                continue
            mid = str(beh.get("source_message_id") or "")
            pnum = beh.get("source_paragraph")
            ref = f"{msg_to_sref[mid]}:p{pnum}" if mid in msg_to_sref and isinstance(pnum, int) and pnum >= 1 else ""
            behavior_compact.append(
                {
                    "subject": str(beh.get("subject_id") or ""),
                    "behavior": str(beh.get("behavior") or ""),
                    "status": str(beh.get("temporal_status") or ""),
                    **({"ref": ref} if ref else {}),
                }
            )

        corr_compact = [
            {
                "earlier_ref": str(c.get("earlier_part") or ""),
                "later_ref": str(c.get("later_part") or ""),
            }
            for c in (group.get("corrections") or ())
            if isinstance(c, dict)
        ]

        boxes_payload.append(
            {
                "box_id": entry["day_box_id"],
                "topic": str(group.get("topic") or ""),
                "time_range": span_label([by_ref[ref].timestamp for ref in group["source_refs"] if ref in by_ref]),
                "category": str(getattr(ev, "event_type", "") or ""),
                "summary": str(getattr(ev, "summary", "") or ""),
                "keywords": list(ev.attributes.get("keywords") or ()),
                **({"behavior_evidence": behavior_compact} if behavior_compact else {}),
                **({"corrections": corr_compact} if corr_compact else {}),
                "turns": turns,
            }
        )

    payload: dict[str, Any] = {
        "valid_actors": list(VALID_ACTORS),
        "valid_phases": list(VALID_PHASES),
        "active_open_loops": list(active_open_loops),
        "recent_chain_tails": list(recent_chain_tails),
        "boxes": boxes_payload,
    }
    if prior_day_nodes:
        payload["prior_day_nodes"] = list(prior_day_nodes)
    return [
        {"role": "system", "content": DAY_NODES_V2_GUIDANCE},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))},
    ]


def _segments_for_rows(rows: Sequence[Any]) -> dict[str, dict]:
    from .formal_box_parts import locations

    segments: dict[str, dict] = {}
    for index, row in enumerate(rows, 1):
        for ref, span in locations(f"s{index}", row.content).items():
            segments[ref] = {
                **span,
                "message_id": row.message_id,
                "speaker": row.role,
                "reported_at": row.timestamp,
                "order": (index, span["span_start"]),
            }
    return segments


def parse_day_nodes_v2(
    raw: Any,
    day_boxes: Sequence[dict[str, Any]],
    *,
    recent_chain_tails: Sequence[Mapping[str, Any]] = (),
    prior_day_nodes: Sequence[Mapping[str, Any]] = (),
) -> tuple[
    dict[int, dict[str, list[dict]]],
    dict[int, dict[str, list[dict]]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    """Validate lightweight whole-day v2 node extraction and isolate bad direct links cleanly."""
    from .day_settlement import MIN_CONTINUATION_CONFIDENCE

    notes: list[str] = []
    value = decode_json_object(raw, root_error="formal_day_nodes_root", required=("boxes",), notes=notes)
    if not isinstance(value["boxes"], list):
        raise EncodingContractError(
            "formal_day_nodes_root",
            repair_details=(f'root.boxes 必须是数组，实际类型：{type(value["boxes"]).__name__}',),
        )

    expected = {entry["day_box_id"]: entry for entry in day_boxes}
    returned: dict[str, list[Any]] = {}
    for idx, item in enumerate(value["boxes"]):
        if not isinstance(item, dict):
            raise EncodingContractError(
                "formal_day_nodes_fields",
                repair_details=(f"boxes[{idx}] 必须是 JSON 对象",),
            )
        day_box_id = item.get("box_id")
        if not isinstance(day_box_id, str) or day_box_id not in expected or day_box_id in returned:
            reason = (
                "必须是非空字符串"
                if not isinstance(day_box_id, str)
                else "重复出现"
                if day_box_id in returned
                else "不在当日 box_id 列表中"
            )
            raise EncodingContractError(
                "formal_day_nodes_box_id",
                repair_details=(f"boxes[{idx}].box_id ({day_box_id!r}) {reason}",),
            )
        if not isinstance(item.get("nodes"), list):
            raise EncodingContractError(
                "formal_day_nodes_fields",
                repair_details=(f"{day_box_id}.nodes 必须是数组",),
            )
        returned[day_box_id] = list(item["nodes"])

    segments_cache: dict[int, dict[str, dict]] = {}
    valid_by_batch: dict[int, dict[str, list[dict]]] = {}
    dropped_by_batch: dict[int, dict[str, list[dict]]] = {}
    valid_slots: dict[tuple[str, int], tuple[dict[str, Any], dict]] = {}
    pending_links: list[tuple[dict[str, Any], dict, dict, int]] = []

    for day_box_id, raw_items in returned.items():
        entry = expected[day_box_id]
        batch_idx = int(entry["batch_idx"])
        raw_box_id = str(entry["raw_box_id"])
        rows = entry["rows"]
        if batch_idx not in segments_cache:
            segments_cache[batch_idx] = _segments_for_rows(rows)
        segments = segments_cache[batch_idx]
        event_behavior_refs = list(entry["event"].attributes.get("behavior_evidence") or ())

        actor_counts: dict[str, int] = {}
        for raw_node in raw_items:
            if isinstance(raw_node, dict):
                actor_name = str(raw_node.get("actor") or "").strip()
                actor_counts[actor_name] = actor_counts.get(actor_name, 0) + 1

        by_local_id: dict[str, dict] = {}
        dropped: list[dict] = []
        for slot_idx, raw_node in enumerate(raw_items, 1):
            try:
                actor_name = str(raw_node.get("actor") or "").strip() if isinstance(raw_node, dict) else ""
                node = build_box_node_proposal(
                    raw_node,
                    group=entry["group"],
                    rows=rows,
                    segments=segments,
                    event_behavior_refs=event_behavior_refs,
                    box_node_count=len(raw_items),
                    same_actor_node_count=actor_counts.get(actor_name, 1),
                )
            except ValueError as exc:
                dropped.append(
                    {
                        "reason": str(exc),
                        "matter": str(raw_node.get("matter", ""))[:80] if isinstance(raw_node, dict) else "",
                    }
                )
                continue
            if node["local_id"] in by_local_id:
                dropped.append({"reason": "duplicate", "matter": node["matter"][:80]})
                continue
            by_local_id[node["local_id"]] = node
            valid_slots[(day_box_id, slot_idx)] = (entry, node)
            pending_links.append((entry, raw_node, node, slot_idx))

        if by_local_id:
            valid_by_batch.setdefault(batch_idx, {})[raw_box_id] = list(by_local_id.values())
        if dropped:
            dropped_by_batch.setdefault(batch_idx, {})[raw_box_id] = dropped

    tails_by_id = {
        str(t.get("tail_node_id") or ""): t
        for t in recent_chain_tails
        if str(t.get("tail_node_id") or "")
    }
    prior_by_id = {
        str(p.get("node_id") or ""): p
        for p in prior_day_nodes
        if str(p.get("node_id") or "")
    }

    link_proposals: list[dict[str, Any]] = []
    uncertain_nodes: list[dict[str, Any]] = []
    dropped_links: list[dict[str, Any]] = []

    for entry, raw_node, node, _slot in pending_links:
        day_box_id = str(entry["day_box_id"])
        status = str(raw_node.get("continues_status") or "new").strip()
        continues_ref = str(raw_node.get("continues_ref") or "").strip()
        basis = str(raw_node.get("link_basis") or "").strip()
        raw_conf = raw_node.get("link_confidence", 0.0)

        if status not in _CONTINUES_STATUSES:
            dropped_links.append({"box_id": day_box_id, "local_id": node["local_id"], "reason": "invalid_continues_status"})
            continue
        if status == "new":
            continue
        if status == "uncertain":
            uncertain_nodes.append(
                {
                    "batch_source_digest": entry["batch_source_digest"],
                    "box_id": entry["raw_box_id"],
                    "day_box_id": day_box_id,
                    "local_id": node["local_id"],
                    "matter": node["matter"],
                    "basis": basis,
                }
            )
            continue

        # status == "continue": validate strictly; drop bad edge without rejecting the valid node.
        if isinstance(raw_conf, bool) or not isinstance(raw_conf, (int, float)):
            dropped_links.append({"box_id": day_box_id, "local_id": node["local_id"], "reason": "invalid_confidence"})
            continue
        conf = float(raw_conf)
        if conf < MIN_CONTINUATION_CONFIDENCE or conf > 1.0:
            dropped_links.append({"box_id": day_box_id, "local_id": node["local_id"], "reason": "low_confidence"})
            continue
        if not basis:
            dropped_links.append({"box_id": day_box_id, "local_id": node["local_id"], "reason": "missing_basis"})
            continue
        if not continues_ref:
            dropped_links.append({"box_id": day_box_id, "local_id": node["local_id"], "reason": "missing_continues_ref"})
            continue

        node_snapshot = {
            "day_box_id": day_box_id,
            "local_id": node["local_id"],
            "matter": node["matter"],
            "phase": node["phase"],
            "reported_at": node["reported_at"],
            "continues_ref": continues_ref,
            "confidence": conf,
        }
        base_prop = {
            "target_batch_idx": int(entry["batch_idx"]),
            "target_batch_source_digest": entry["batch_source_digest"],
            "target_box_id": entry["raw_box_id"],
            "target_day_box_id": day_box_id,
            "target_local_id": node["local_id"],
            "target_matter": node["matter"],
            "target_reported_at": node["reported_at"],
            "basis": basis,
            "confidence": conf,
            "node_snapshot": node_snapshot,
        }
        if continues_ref in tails_by_id:
            link_proposals.append(
                {**base_prop, "ref_kind": "historical", "matched_node_id": continues_ref}
            )
            continue
        if continues_ref in prior_by_id:
            prior = prior_by_id[continues_ref]
            prior_ts = str(prior.get("reported_at") or "")
            if not prior_ts or instant(prior_ts) >= instant(node["reported_at"]):
                dropped_links.append({"box_id": day_box_id, "local_id": node["local_id"], "reason": "invalid_order"})
                continue
            link_proposals.append(
                {**base_prop, "ref_kind": "prior_day", "matched_node_id": continues_ref}
            )
            continue
        if "#" in continues_ref:
            ref_box, raw_idx = continues_ref.rsplit("#", 1)
            if ref_box == day_box_id:
                dropped_links.append({"box_id": day_box_id, "local_id": node["local_id"], "reason": "same_box_edge"})
                continue
            try:
                slot = int(raw_idx)
            except ValueError:
                slot = 0
            matched_pair = valid_slots.get((ref_box, slot))
            if matched_pair is None:
                dropped_links.append({"box_id": day_box_id, "local_id": node["local_id"], "reason": "unknown_continues_ref"})
                continue
            prev_entry, prev_node = matched_pair
            if instant(prev_node["reported_at"]) >= instant(node["reported_at"]):
                dropped_links.append({"box_id": day_box_id, "local_id": node["local_id"], "reason": "invalid_order"})
                continue
            link_proposals.append(
                {
                    **base_prop,
                    "ref_kind": "same_run_box_node",
                    "matched_batch_idx": int(prev_entry["batch_idx"]),
                    "matched_batch_source_digest": prev_entry["batch_source_digest"],
                    "matched_box_id": prev_entry["raw_box_id"],
                    "matched_local_id": prev_node["local_id"],
                }
            )
            continue
        dropped_links.append({"box_id": day_box_id, "local_id": node["local_id"], "reason": "unknown_continues_ref"})

    return valid_by_batch, dropped_by_batch, link_proposals, uncertain_nodes, dropped_links


def day_nodes_messages(
    rows: Sequence[Any],
    groups: dict,
    events: Sequence[Any],
    *,
    active_open_loops: Sequence[dict[str, Any]] = (),
    recent_chain_tails: Sequence[dict[str, Any]] = (),
    max_part_chars: int = 320,
) -> list[dict[str, str]]:
    """Build compact whole-day material with owned part_refs for strict span grounding."""
    by_ref = {f"s{idx}": row for idx, row in enumerate(rows, 1)}
    paragraphs_by_ref = {ref: summary_paragraphs(ref, row) for ref, row in by_ref.items()}
    summary_by_box_id = {
        str(ev.attributes.get("formal_box_group_id") or ""): ev
        for ev in events
        if ev.attributes.get("formal_box_group_id")
    }

    boxes_payload: list[dict[str, Any]] = []
    for box in groups.get("boxes", ()):
        box_id = str(box["box_id"])
        ev = summary_by_box_id.get(box_id)
        owned_set = set(box.get("owned_part_refs") or ())
        parts_list: list[dict[str, str]] = []
        for sref in box.get("source_refs") or ():
            row = by_ref.get(sref)
            if row is None:
                continue
            speaker = _speaker_tag(row)
            for pref, ptext in paragraphs_by_ref.get(sref, {}).items():
                if pref not in owned_set:
                    continue
                clean = _clip_snippet(ptext, max_part_chars)
                if clean:
                    parts_list.append({"part_ref": pref, "speaker": speaker, "text": clean})
        if not parts_list:
            continue
        boxes_payload.append(
            {
                "box_id": box_id,
                "topic": str(box.get("topic") or ""),
                "time_range": span_label([by_ref[ref].timestamp for ref in box["source_refs"] if ref in by_ref]),
                "summary": str(getattr(ev, "summary", "") or ""),
                "category": str(getattr(ev, "event_type", "") or ""),
                "parts": parts_list,
            }
        )

    payload = {
        "valid_actors": list(VALID_ACTORS),
        "valid_phases": list(VALID_PHASES),
        "active_open_loops": list(active_open_loops),
        "recent_chain_tails": list(recent_chain_tails),
        "boxes": boxes_payload,
    }
    return [
        {"role": "system", "content": DAY_NODES_GUIDANCE},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))},
    ]


def parse_day_nodes(
    raw: Any,
    rows: Sequence[Any],
    groups: dict,
) -> tuple[dict[str, list[dict]], dict[str, list[dict]]]:
    """Validate whole-day node extraction strictly against box ownership and live spans."""
    notes: list[str] = []
    value = decode_json_object(raw, root_error="formal_day_nodes_root", required=("boxes",), notes=notes)
    if not isinstance(value["boxes"], list):
        raise EncodingContractError(
            "formal_day_nodes_root",
            repair_details=(f'root.boxes 必须是数组，实际类型：{type(value["boxes"]).__name__}',),
        )
    expected = {str(box["box_id"]): box for box in groups.get("boxes", ())}
    returned: dict[str, dict] = {}
    for idx, item in enumerate(value["boxes"]):
        if not isinstance(item, dict):
            raise EncodingContractError(
                "formal_day_nodes_fields",
                repair_details=(f"boxes[{idx}] 必须是 JSON 对象",),
            )
        box_id = item.get("box_id")
        if not isinstance(box_id, str) or box_id not in expected or box_id in returned:
            reason = (
                "必须是非空字符串"
                if not isinstance(box_id, str)
                else "重复出现"
                if box_id in returned
                else "不在当日 box_id 列表中"
            )
            raise EncodingContractError(
                "formal_day_nodes_box_id",
                repair_details=(f"boxes[{idx}].box_id ({box_id!r}) {reason}",),
            )
        if not isinstance(item.get("nodes"), list):
            raise EncodingContractError(
                "formal_day_nodes_fields",
                repair_details=(f"{box_id}.nodes 必须是数组",),
            )
        returned[box_id] = {"nodes": item["nodes"]}
    return extract_box_nodes(returned, rows, groups)


def attach_day_nodes(
    parsed: Any,
    groups: dict,
    valid_nodes: dict[str, list[dict]],
    dropped_nodes: dict[str, list[dict]],
):
    """Attach validated whole-day episode nodes onto matching formal EventDraft objects."""
    del groups
    updated_events = []
    for event in parsed.events:
        box_id = str(event.attributes.get("formal_box_group_id") or "")
        attrs = dict(event.attributes)
        if box_id in valid_nodes and valid_nodes[box_id]:
            attrs["formal_episode_nodes"] = valid_nodes[box_id]
        else:
            attrs.pop("formal_episode_nodes", None)
        if box_id in dropped_nodes and dropped_nodes[box_id]:
            attrs["formal_nodes_dropped"] = dropped_nodes[box_id]
        else:
            attrs.pop("formal_nodes_dropped", None)
        updated_events.append(replace(event, attributes=attrs))
    return replace(parsed, events=tuple(updated_events))
