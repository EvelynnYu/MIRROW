"""Short-batch semantic nomination and linear continuation review for episode nodes."""
from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from .day_settlement import MIN_CONTINUATION_CONFIDENCE, _OUTCOME_REASONS
from .day_settlement_checkpoint import _digest
from .day_settlement_lineage import effective_event_status_sql
from .episode_node_chains import EpisodeNodeGraph, attach_node_link
from .formal_box_nodes import nomination_text, verify_node_sources
from .source_time import instant
from .tool_source_projection import is_lookup_record

EPISODE_NODE_PROMPT_VERSION = "episode-node-continuation-v2"
LEGACY_EPISODE_NODE_PROMPT_VERSION = "episode-node-continuation-v1"
_ACCEPTED_BATCH_PROMPT_VERSIONS = frozenset(
    {LEGACY_EPISODE_NODE_PROMPT_VERSION, EPISODE_NODE_PROMPT_VERSION}
)

MAX_NODE_PAIRS_PER_PACKET = 24
MAX_NODE_PACKET_BYTES = 14800
MAX_COMPETING_CHAINS_PER_TARGET = 2
CROSS_DAY_NOMINATION_MIN_SIM = 0.56
CROSS_DAY_BOX_RANK_MIN_SIM = 0.54
CROSS_DAY_ANCHOR_MIN_SIM = 0.42
CROSS_DAY_ANCHOR_MAX_MIN_SIM = 0.50
SAME_DAY_BOX_RANK_MIN_SIM = 0.40
BOX_RANK_FLOOR_SIM = 0.45
_TERMINAL_PHASES = frozenset({"取消", "结束"})

_STRICT_ID_VALUE_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_TOOL_ENTITY_FAMILIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "create_scheduled_task": ("scheduled_task", ("task_id", "schedule_id", "reminder_id")),
    "manage_scheduled_task": ("scheduled_task", ("task_id", "schedule_id", "reminder_id")),
    "schedule_self_task": ("scheduled_task", ("task_id", "schedule_id", "reminder_id")),
    "schedule_checkup": ("scheduled_task", ("task_id", "schedule_id", "reminder_id")),
    "manage_ledger": ("ledger", ("entry_id", "ledger_id")),
    "keep_in_mind": ("open_loop", ("loop_id",)),
    "manage_calendar": ("calendar", ("event_id", "schedule_id")),
}
_READONLY_TOOL_ACTIONS = frozenset({"list", "query", "detail", "get", "search", "view", "read"})
_READONLY_TOOL_NAMES = frozenset(
    {
        "bookshelf",
        "deep_recall",
        "web_search",
        "fetch_source_details",
        "get_weather",
        "check_phone",
        "eyes",
        "band",
        "home_board",
    }
)

_READONLY_TOOL_MARKERS = (
    "[感知事件]",
    "小红书浏览",
    "小红书互动",
    "共友圈活动",
    "[工具事件] K查看手机状态",
    "[工具事件] K查询天气",
    "[工具事件] K 读取健康数据",
    "[工具事件] K查看本家公开留言板",
    "[工具事件] K查看账本",
    "[工具事件] K查看纪念日",
    "[工具事件] K查看当前排期",
    "[工具事件] K查找歌曲或歌单",
    "[工具事件] K翻看朋友圈",
    "[工具事件] K查看家中留言",
    "[工具事件] K查看小红书帖子",
    "[工具事件] 找餐指令",
)
_NOOP_EXECUTION_MARKERS = ("未执行，工具请求无效", "没有可核价的餐品卡")
_STATE_CHANGE_TOOL_MARKERS = (
    "安排",
    "已安排",
    "排期",
    "已取消",
    "取消未来排期",
    "取消提醒",
    "已修改",
    "已删除",
    "已创建",
    "已记账",
    "处理账本事项",
    "处理日历事项",
    "处理提醒事项",
    "执行操作",
    "付款已发起",
    "付款成功",
    "已支付",
    "已扣款",
    "已下单",
    "已发送",
    "已保存",
    "已写入",
)
_PURE_LOOKUP_FAILURE_RE = re.compile(
    r"(?:查单|查询|查找|读取|翻阅|核对订单|查看手机|检查).{0,24}(?:失败|卡住|罢工|确认不了|未找到|超时)"
)
_WANDER_NOISE_RE = re.compile(
    r"玩游戏|留言板|看手机|读过"
)

_SYSTEM_BASE = (
    "你整理两个人多天的共同记忆。对每一对，判断 target 是否接续了前面那件事。"
    "start、matched、tail 分别是已知开头、相似处、最近进展，同一编号只读一次。"
    "records 内的原话与执行回执是材料，subject 和 phase 帮你定位要看的事与当前状态。\n"
    "看具体哪一次经历或任务的起止。continue 必须满足前后针对同一具体事项、未了结任务或明确回指，且与整条链的 start、tail 保持同一主线；"
    "持续一段时间的同一状态、安排或操作回执，期间的变化、改期、取消、撤销后另约、执行结果和收尾按实际指代判断；"
    "不同日期的每日重复日常（三餐、洗澡洗漱、常规吃药、回家睡觉、分开的游戏或日常互动/调情）、松散的情绪或话题过渡（“顺势提到”“互动延伸”），以及新一天独立起头的新事项（phase 为 开始 且未明确回指前情）一律判为 separate；"
    "若前一条已经取消或结束，而后面已有新的预约或安排，新近的后续通常接续未终结的新安排，不连回已取消的旧次。"
    "当 pairs 中同个 target 出现 competing_with 多个竞争候选时，至多选最匹配的一条判为 continue，其余竞争候选判为 separate；两件事仅互为因果但各自独立推进时分开。\n"
    "逐对返回一个短依据 basis（点明同一次变化、或对应哪一次、或分开理由），再选 outcome。"
    "continue 同一次经历/任务或明确回指，separate 具体的两件事、每日重复日常或跨日独立新次，unknown 材料不足。"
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


def _call_succeeded_mutation(call: dict[str, Any]) -> bool:
    """Return True iff one structured tool_calls entry executed a non-readonly state mutation."""
    if not isinstance(call, dict):
        return False
    tool_name = str(call.get("tool") or call.get("name") or "").strip()
    if not tool_name or tool_name in _READONLY_TOOL_NAMES:
        return False
    params = call.get("parameters")
    if isinstance(params, dict):
        action = str(params.get("action") or "").strip().casefold()
        if action in _READONLY_TOOL_ACTIONS:
            return False
    status = str(call.get("status") or "").strip().casefold()
    if status in {"rejected", "failed", "failure", "error", "cancelled"} or call.get("success") is False:
        return False
    return call.get("success") is True or status in {"success", "completed", "complete"}


def _extract_trusted_tool_entities(tool_calls: Sequence[dict[str, Any]]) -> tuple[tuple[str, str, str], ...]:
    """Extract deterministic entity IDs strictly from trusted structured tool execution fields."""
    ids: list[tuple[str, str, str]] = []
    for call in tool_calls:
        if not _call_succeeded_mutation(call):
            continue
        tool_name = str(call.get("tool") or call.get("name") or "").strip()
        family, allowed_keys = _TOOL_ENTITY_FAMILIES.get(tool_name, (tool_name, ("order_id",)))
        extra = call.get("extra_data") if isinstance(call.get("extra_data"), dict) else {}
        containers: list[dict[str, Any]] = []
        if extra:
            containers.append(extra)
            for subkey in ("schedule_receipt", "open_loop_receipt"):
                sub = extra.get(subkey)
                if isinstance(sub, dict):
                    containers.append(sub)
        params = call.get("parameters")
        if isinstance(params, dict):
            containers.append(params)
        for container in containers:
            for key in allowed_keys:
                raw_val = container.get(key)
                if isinstance(raw_val, str):
                    clean_val = raw_val.strip()
                    if _STRICT_ID_VALUE_RE.fullmatch(clean_val):
                        ids.append((family, key, clean_val))
    return tuple(dict.fromkeys(ids))


def _extract_entity_ids(
    node: dict,
    messages_by_id: dict,
    tool_calls_by_msg_id: dict[str, list[dict[str, Any]]] | None = None,
) -> tuple[tuple[str, str, str], ...]:
    """Extract deterministic entity IDs strictly from verified tool_event receipts, never prose."""
    if not tool_calls_by_msg_id:
        return ()
    ids: list[tuple[str, str, str]] = []
    for anchor in node.get("anchors") or ():
        if not anchor.get("direct"):
            continue
        row = messages_by_id.get(anchor["message_id"])
        if row is None or row.role != "event" or (getattr(row, "event_type", "") or "").strip() != "tool_event":
            continue
        calls = tool_calls_by_msg_id.get(row.message_id) or ()
        if calls:
            ids.extend(_extract_trusted_tool_entities(calls))
    return tuple(dict.fromkeys(ids))


def _is_state_changing_k_receipt_anchor(
    row: Any,
    snippet: str,
    tool_calls: Sequence[dict[str, Any]] | None = None,
) -> bool:
    """Return True iff one direct anchor row is a state-changing K execution receipt (never wander reflection or lookup)."""
    ev_type = (getattr(row, "event_type", "") or "").strip()
    if getattr(row, "role", "") != "event" or not ev_type or ev_type == "wander_activity":
        return False
    full_text = str(getattr(row, "content", "") or "")
    text = str(snippet or "") or full_text
    if is_lookup_record(full_text) or is_lookup_record(text):
        return False
    if any(marker in full_text for marker in _READONLY_TOOL_MARKERS) or any(
        marker in text for marker in _READONLY_TOOL_MARKERS
    ):
        return False
    if any(marker in full_text for marker in _NOOP_EXECUTION_MARKERS):
        return False

    has_mutation = any(m in full_text or m in text for m in _STATE_CHANGE_TOOL_MARKERS)
    if _PURE_LOOKUP_FAILURE_RE.search(full_text) and not any(
        m in full_text for m in ("安排", "已取消", "下单", "付款已发起", "付款成功", "已支付", "已扣款")
    ):
        return False

    if ev_type == "power_schedule":
        return True
    if ev_type == "tool_event":
        if tool_calls:
            return any(_call_succeeded_mutation(c) for c in tool_calls) or (
                "付款已发起" in full_text
                and not any(str(c.get("status") or "").strip().casefold() == "rejected" for c in tool_calls)
            )
        return has_mutation
    if ev_type == "reminder_decision":
        return has_mutation
    return False


def _is_eligible_target_node(
    node: dict,
    messages_by_id: dict,
    tool_calls_by_msg_id: dict[str, list[dict[str, Any]]] | None = None,
) -> bool:
    """Admit 人类伙伴 own nodes and verified state-changing K execution receipts as continuation targets."""
    if node["actor"] == "human" and node["evidence_kind"] == "own":
        return True
    if node["actor"] != "k" or node["evidence_kind"] not in {"receipt", "mixed"}:
        return False
    tc_map = tool_calls_by_msg_id or {}
    for anchor in node.get("anchors") or ():
        if not anchor.get("direct"):
            continue
        row = messages_by_id.get(anchor["message_id"])
        if row is None:
            continue
        snippet = row.content[int(anchor["span_start"]) : int(anchor["span_end"])]
        if _is_state_changing_k_receipt_anchor(row, snippet, tc_map.get(row.message_id)):
            return True
    return False


def _compatible_k_node(
    node: dict,
    messages_by_id: dict,
    tool_calls_by_msg_id: dict[str, list[dict[str, Any]]] | None = None,
) -> bool:
    """Allow compatible K chat nodes or verified state-changing K receipts in the prior pool."""
    if node["actor"] != "k":
        return False
    tc_map = tool_calls_by_msg_id or {}
    for anchor in node["anchors"]:
        row = messages_by_id.get(anchor["message_id"])
        if row is None:
            return False
        ev_type = getattr(row, "event_type", "") or ""
        if row.role in ("user", "assistant") and not ev_type:
            continue
        if row.role == "event" and ev_type in {"tool_event", "power_schedule", "reminder_decision"}:
            snippet = row.content[int(anchor["span_start"]) : int(anchor["span_end"])]
            if anchor.get("direct") and is_lookup_record(row.content):
                return False
            if anchor.get("direct") and any(m in row.content for m in _READONLY_TOOL_MARKERS):
                return False
            if (
                not anchor.get("direct")
                or _is_state_changing_k_receipt_anchor(row, snippet, tc_map.get(row.message_id))
                or ev_type == "tool_event"
            ):
                continue
        if row.role == "event" and ev_type == "wander_activity" and not _WANDER_NOISE_RE.search(row.content):
            continue
        return False
    return True


def _node_evidence(node: dict, messages_by_id: dict) -> dict:
    statements = []
    for anchor in node["anchors"]:
        row = messages_by_id[anchor["message_id"]]
        ev_type = getattr(row, "event_type", "") or ""
        label = ev_type if (row.role == "event" and ev_type) else row.role
        snippet = row.content[int(anchor["span_start"]) : int(anchor["span_end"])]
        statements.append([row.timestamp, label, snippet])
    return {"subject": node["matter"], "phase": str(node.get("phase") or ""), "statements": statements}


def _receipt_nomination_text(node: dict, messages_by_id: dict) -> str:
    """Include verified event/tool receipt text alongside chat utterances for K execution nodes."""
    base = nomination_text(node["matter"], node["actor"], node["anchors"], messages_by_id)
    if node["actor"] != "k" or node["evidence_kind"] not in {"receipt", "mixed"}:
        return base
    parts = []
    for anchor in node.get("anchors") or ():
        if not anchor.get("direct"):
            continue
        row = messages_by_id.get(anchor["message_id"])
        if row is None:
            continue
        snippet = row.content[int(anchor["span_start"]) : int(anchor["span_end"])].strip()
        if snippet:
            parts.append(snippet)
    joined = " ".join(parts).strip()
    if not joined:
        return base or node["matter"]
    return f"{node['matter']} {joined}".strip()


def _load_verified_context(
    connection: sqlite3.Connection,
    source: Any,
    *,
    active_date: str,
    source_namespace: str,
    graph: EpisodeNodeGraph | None = None,
) -> tuple[EpisodeNodeGraph, dict[str, Any], dict[str, dict], dict[str, dict], dict[str, str]]:
    active_graph = graph or EpisodeNodeGraph(
        connection, source_namespace=source_namespace, up_to_date=active_date
    )
    all_nodes = active_graph.nodes
    if not all_nodes:
        return active_graph, {}, {}, {}, {}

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
        nom_by_id[nid] = _receipt_nomination_text(node, messages_by_id)
    return active_graph, messages_by_id, verified, evidence_by_id, nom_by_id


def _load_tool_calls_for_messages(source: Any, messages_by_id: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Read trusted JSON tool_calls strictly for verified tool_event rows when supported by source."""
    if not hasattr(source, "read_tool_calls"):
        return {}
    tool_msg_ids = tuple(
        sorted(
            mid
            for mid, row in messages_by_id.items()
            if getattr(row, "role", "") == "event" and (getattr(row, "event_type", "") or "").strip() == "tool_event"
        )
    )
    return source.read_tool_calls(tool_msg_ids) if tool_msg_ids else {}


def find_deterministic_entity_links(
    connection: sqlite3.Connection,
    source: Any,
    *,
    active_date: str,
    source_namespace: str = "mainline",
    graph: EpisodeNodeGraph | None = None,
) -> tuple[list[dict[str, Any]], EpisodeNodeGraph]:
    """Find unambiguous exact entity-ID continuation links from trusted tool receipts only."""
    active_graph, messages_by_id, verified, _evidence, _nom = _load_verified_context(
        connection,
        source,
        active_date=active_date,
        source_namespace=source_namespace,
        graph=graph,
    )
    if not verified:
        return [], active_graph

    tool_calls_by_msg_id = _load_tool_calls_for_messages(source, messages_by_id)
    if not tool_calls_by_msg_id:
        return [], active_graph

    entity_ids_by_node: dict[str, tuple[tuple[str, str, str], ...]] = {
        nid: _extract_entity_ids(node, messages_by_id, tool_calls_by_msg_id) for nid, node in verified.items()
    }
    day_targets = sorted(
        (nid for nid, node in verified.items() if node["active_date"] == active_date),
        key=lambda nid: (instant(verified[nid]["reported_at"]), verified[nid]["event_id"], nid),
    )

    matches: list[dict[str, Any]] = []
    for target_id in day_targets:
        if target_id in active_graph.prev_by_child:
            continue
        target = verified[target_id]
        if not _is_eligible_target_node(target, messages_by_id, tool_calls_by_msg_id):
            continue
        t_entities = set(entity_ids_by_node.get(target_id) or ())
        if not t_entities:
            continue
        target_time = instant(target["reported_at"])

        by_root: dict[str, list[tuple[str, tuple[str, str, str]]]] = {}
        for pid, pnode in verified.items():
            if pnode["event_id"] == target["event_id"]:
                continue
            if instant(pnode["reported_at"]) >= target_time:
                continue
            shared = t_entities & set(entity_ids_by_node.get(pid) or ())
            if not shared:
                continue
            root_id = active_graph.root(pid)
            for key_val in sorted(shared):
                by_root.setdefault(root_id, []).append((pid, key_val))

        if len(by_root) != 1:
            continue
        root_id, hits = next(iter(by_root.items()))
        matched_id, key_val = max(hits, key=lambda it: (instant(verified[it[0]]["reported_at"]), it[0]))
        tail_id = active_graph.tail(matched_id)
        if tail_id not in verified:
            continue
        if verified[tail_id]["event_id"] == target["event_id"]:
            continue
        if instant(verified[tail_id]["reported_at"]) >= target_time:
            continue
        matches.append(
            {
                "matched_node_id": matched_id,
                "expected_tail_id": tail_id,
                "candidate_root_id": root_id,
                "target_node_id": target_id,
                "tool_family": key_val[0],
                "entity_kind": key_val[1],
                "entity_id": key_val[2],
            }
        )
    return matches, active_graph


def _select_competing_chains(
    prior_ids: Sequence[str],
    scores: Sequence[float],
    *,
    verified: dict[str, dict],
    active_graph: EpisodeNodeGraph,
    target: dict,
    target_time: datetime,
    active_date: str,
    threshold: float,
    whole_rank_by_box: dict[str, int] | None = None,
    query_rank_by_box: dict[str, int] | None = None,
    nom_by_id: dict[str, str] | None = None,
    scorer: Any = None,
    target_query: str = "",
) -> list[tuple[str, str, float, str]]:
    """Fold scored priors by root chain and select up to 2 competing chains with a terminal-tail slot."""
    best_by_root: dict[str, tuple[str, str, float]] = {}
    target_phase = str(target.get("phase") or "").strip()
    for pid, sim in zip(prior_ids, scores):
        root_id = active_graph.root(pid)
        tail_id = active_graph.tail(pid)
        if tail_id not in verified:
            continue
        tail_node = verified[tail_id]
        if tail_node["event_id"] == target["event_id"] or instant(tail_node["reported_at"]) >= target_time:
            continue
        is_cross_day = str(tail_node.get("active_date") or "") < active_date
        if is_cross_day and str(tail_node.get("phase") or "").strip() in _TERMINAL_PHASES and target_phase == "开始":
            continue
        prev = best_by_root.get(root_id)
        if prev is None or (sim, verified[pid]["reported_at"], pid) > (prev[2], verified[prev[0]]["reported_at"], prev[0]):
            best_by_root[root_id] = (pid, tail_id, float(sim))

    if not best_by_root:
        return []

    ranked_roots = sorted(
        ((root_id, pid, tail_id, sim) for root_id, (pid, tail_id, sim) in best_by_root.items()),
        key=lambda it: (-it[3], verified[it[2]]["reported_at"], it[1]),
    )
    anchor_scores_by_nid: dict[str, float] = {}
    if scorer is not None and nom_by_id and target_query:
        anchor_nids = list(
            dict.fromkeys(
                nid
                for root_id, _pid, tail_id, _sim in ranked_roots
                if str(verified[tail_id].get("active_date") or "") < active_date and root_id != tail_id
                for nid in (root_id, tail_id)
            )
        )
        if anchor_nids:
            anchor_docs = [nom_by_id.get(nid) or verified[nid]["matter"] for nid in anchor_nids]
            anchor_scores_by_nid = dict(
                zip(anchor_nids, _score_texts(scorer, target_query, anchor_docs), strict=True)
            )

    filtered_roots: list[tuple[str, str, str, float]] = []
    for root_id, pid, tail_id, sim in ranked_roots:
        is_cross_day = str(verified[tail_id].get("active_date") or "") < active_date
        if is_cross_day:
            cand_box = verified[pid]["event_id"]
            cand_box_rank = min(
                (whole_rank_by_box or {}).get(cand_box, 999999),
                (query_rank_by_box or {}).get(cand_box, 999999),
            )
            if sim < max(threshold, CROSS_DAY_NOMINATION_MIN_SIM) and not (
                cand_box_rank <= 3 and sim >= CROSS_DAY_BOX_RANK_MIN_SIM
            ):
                continue
            if root_id != tail_id and root_id in anchor_scores_by_nid and tail_id in anchor_scores_by_nid:
                root_sim = anchor_scores_by_nid[root_id]
                tail_sim = anchor_scores_by_nid[tail_id]
                if (
                    max(root_sim, tail_sim) < CROSS_DAY_ANCHOR_MAX_MIN_SIM
                    or min(root_sim, tail_sim) < CROSS_DAY_ANCHOR_MIN_SIM
                ):
                    continue
        filtered_roots.append((root_id, pid, tail_id, sim))

    if not filtered_roots:
        return []
    ranked_roots = filtered_roots
    top_root, top_pid, top_tail_id, top_sim = ranked_roots[0]
    top_box = verified[top_pid]["event_id"]
    box_rank = min(
        (whole_rank_by_box or {}).get(top_box, 999999),
        (query_rank_by_box or {}).get(top_box, 999999),
    )
    if top_sim < threshold and (box_rank > 3 or top_sim < SAME_DAY_BOX_RANK_MIN_SIM):
        return []

    selected: list[tuple[str, str, float, str]] = [(top_pid, top_tail_id, top_sim, top_root)]
    top_tail_phase = str(verified[top_tail_id].get("phase") or "").strip()

    if len(ranked_roots) >= 2 and MAX_COMPETING_CHAINS_PER_TARGET >= 2:
        if top_tail_phase in _TERMINAL_PHASES:
            min_nonterm = max(0.45, top_sim - 0.14)
            nonterm_candidates = [
                it
                for it in ranked_roots[1:]
                if str(verified[it[2]].get("phase") or "").strip() not in _TERMINAL_PHASES
                and it[3] >= min_nonterm
            ]
            if nonterm_candidates:
                # Prefer highest semantic score; use occurrence time strictly to break ties.
                sec_root, sec_pid, sec_tail_id, sec_sim = max(
                    nonterm_candidates,
                    key=lambda it: (
                        round(it[3], 6),
                        instant(verified[it[2]]["reported_at"]),
                        it[1],
                    ),
                )
                selected.append((sec_pid, sec_tail_id, sec_sim, sec_root))
        else:
            sec_root, sec_pid, sec_tail_id, sec_sim = ranked_roots[1]
            # Only add a second non-terminal competing chain when both come from prior settled days
            # and score cleanly within margin (avoids duplicating unlinked same-day siblings).
            if (
                verified[top_tail_id]["active_date"] < active_date
                and verified[sec_tail_id]["active_date"] < active_date
                and sec_sim >= max(threshold, top_sim - 0.08)
            ):
                selected.append((sec_pid, sec_tail_id, sec_sim, sec_root))

    return selected


def nominate_day_node_pairs(
    connection: sqlite3.Connection,
    source: Any,
    *,
    active_date: str,
    source_namespace: str = "mainline",
    scorer: Any,
    graph: EpisodeNodeGraph | None = None,
) -> tuple[list[tuple[str, str, str]], dict[str, dict], EpisodeNodeGraph]:
    """Select verified chain-folded prior-node pairs (up to 2 competing chains per target)."""
    active_graph, messages_by_id, verified, evidence_by_id, nom_by_id = _load_verified_context(
        connection,
        source,
        active_date=active_date,
        source_namespace=source_namespace,
        graph=graph,
    )
    if not verified:
        return [], {}, active_graph
    tool_calls_by_msg_id = _load_tool_calls_for_messages(source, messages_by_id)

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
    for target_id in day_targets:
        if target_id in active_graph.prev_by_child:
            continue
        target = verified[target_id]
        if not _is_eligible_target_node(target, messages_by_id, tool_calls_by_msg_id):
            continue
        target_query = nom_by_id.get(target_id) or target["matter"]
        target_time = instant(target["reported_at"])
        is_k_target = target["actor"] == "k"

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
            for rank_idx, (eid, box_sim) in enumerate(box_cache[whole_key], 1):
                if float(box_sim) >= BOX_RANK_FLOOR_SIM:
                    whole_rank_by_box[eid] = rank_idx
            qs = _score_texts(scorer, target_query, box_summaries)
            for rank_idx, (eid, box_sim) in enumerate(
                sorted(zip(eligible_boxes, qs), key=lambda it: (-it[1], it[0])), 1
            ):
                if float(box_sim) >= BOX_RANK_FLOOR_SIM:
                    query_rank_by_box[eid] = rank_idx

        if not is_k_target:
            own_priors = [
                pid
                for pid, pnode in verified.items()
                if pnode["actor"] == "human"
                and pnode["evidence_kind"] == "own"
                and pnode["event_id"] != target["event_id"]
                and instant(pnode["reported_at"]) < target_time
            ]
            if own_priors:
                prior_docs = [nom_by_id.get(pid) or verified[pid]["matter"] for pid in own_priors]
                own_scores = _score_texts(scorer, target_query, prior_docs)
                primary_selected = _select_competing_chains(
                    own_priors,
                    own_scores,
                    verified=verified,
                    active_graph=active_graph,
                    target=target,
                    target_time=target_time,
                    active_date=active_date,
                    threshold=0.50,
                    whole_rank_by_box=whole_rank_by_box,
                    query_rank_by_box=query_rank_by_box,
                    nom_by_id=nom_by_id,
                    scorer=scorer,
                    target_query=target_query,
                )
                if primary_selected:
                    for matched_pid, tail_id, _sim, _root in primary_selected:
                        pairs.append((matched_pid, tail_id, target_id))
                    continue

            # Unpaired same-day companion K recovery (0.60 title + utterance floor).
            k_priors = [
                pid
                for pid, pnode in verified.items()
                if pnode["active_date"] == active_date
                and pnode["event_id"] != target["event_id"]
                and instant(pnode["reported_at"]) < target_time
                and _compatible_k_node(pnode, messages_by_id, tool_calls_by_msg_id)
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
                comp_pids = [it[0] for it in qualified]
                comp_scores = [(it[1] + it[2]) / 2.0 for it in qualified]
                selected = _select_competing_chains(
                    comp_pids,
                    comp_scores,
                    verified=verified,
                    active_graph=active_graph,
                    target=target,
                    target_time=target_time,
                    active_date=active_date,
                    threshold=0.60,
                    nom_by_id=nom_by_id,
                    scorer=scorer,
                    target_query=target_query,
                )
                for matched_pid, tail_id, _sim, _root in selected:
                    pairs.append((matched_pid, tail_id, target_id))
            continue

        # Eligible K state-changing execution receipt target: compare against prior human own + compatible K chains.
        combined_priors = [
            pid
            for pid, pnode in verified.items()
            if pnode["event_id"] != target["event_id"]
            and instant(pnode["reported_at"]) < target_time
            and (
                (pnode["actor"] == "human" and pnode["evidence_kind"] == "own")
                or _compatible_k_node(pnode, messages_by_id, tool_calls_by_msg_id)
            )
        ]
        if not combined_priors:
            continue
        c_full_docs = [nom_by_id.get(pid) or verified[pid]["matter"] for pid in combined_priors]
        c_title_docs = [verified[pid]["matter"] for pid in combined_priors]
        c_full_scores = _score_texts(scorer, target_query, c_full_docs)
        c_title_scores = _score_texts(scorer, target["matter"], c_title_docs)
        qualified = [
            (pid, min(fs, ts))
            for pid, fs, ts in zip(combined_priors, c_full_scores, c_title_scores)
            if min(fs, ts) >= 0.58 or fs >= 0.66
        ]
        if qualified:
            q_pids = [it[0] for it in qualified]
            q_scores = [it[1] for it in qualified]
            selected = _select_competing_chains(
                q_pids,
                q_scores,
                verified=verified,
                active_graph=active_graph,
                target=target,
                target_time=target_time,
                active_date=active_date,
                threshold=0.55,
                nom_by_id=nom_by_id,
                scorer=scorer,
                target_query=target_query,
            )
            for matched_pid, tail_id, _sim, _root in selected:
                pairs.append((matched_pid, tail_id, target_id))

    return pairs, evidence_by_id, active_graph


def make_node_packet(
    active_date: str,
    pairs: Sequence[tuple[str, str, str]],
    evidence_by_id: dict[str, dict],
    graph: EpisodeNodeGraph,
) -> dict:
    """Build one compact alias-bound packet with start/matched/tail/target nodes and competing markers."""
    expanded = [(graph.root(old), old, tail, target) for old, tail, target in pairs]
    aliases = {
        nid: f"e{idx}"
        for idx, nid in enumerate(dict.fromkeys(k for row in expanded for k in row), 1)
    }
    refs_by_target: dict[str, list[str]] = {}
    ref_list: list[tuple[str, tuple[str, str, str, str]]] = []
    for idx, row in enumerate(expanded, 1):
        ref = f"p{idx:02d}"
        ref_list.append((ref, row))
        refs_by_target.setdefault(row[3], []).append(ref)

    links: dict[str, dict[str, Any]] = {}
    for ref, (start, old, tail, target) in ref_list:
        entry: dict[str, Any] = {
            "start": aliases[start],
            "matched": aliases[old],
            "tail": aliases[tail],
            "target": aliases[target],
        }
        siblings = [r for r in refs_by_target[target] if r != ref]
        if siblings:
            entry["competing_with"] = siblings
        links[ref] = entry
    records = {alias: evidence_by_id[nid] for nid, alias in aliases.items()}
    return {"as_of": active_date, "records": records, "pairs": links}


def build_node_review_packets(
    active_date: str,
    pairs: Sequence[tuple[str, str, str]],
    evidence_by_id: dict[str, dict],
    graph: EpisodeNodeGraph,
) -> list[dict]:
    """Chunk candidate pairs into short batches (<=24 pairs, <14.8KB JSON), keeping competing chains together."""
    if not pairs:
        return []
    system_content = _SYSTEM_BASE + json.dumps(
        {k: sorted(v) for k, v in _OUTCOME_REASONS.items()},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    groups: list[list[tuple[str, str, str]]] = []
    group_by_target: dict[str, int] = {}
    for pair in pairs:
        target_id = pair[2]
        if target_id in group_by_target:
            groups[group_by_target[target_id]].append(pair)
        else:
            group_by_target[target_id] = len(groups)
            groups.append([pair])

    packets: list[dict] = []
    g_idx = 0
    while g_idx < len(groups):
        current_groups = 1
        while g_idx + current_groups < len(groups):
            candidate_pairs = [
                pair for grp in groups[g_idx : g_idx + current_groups + 1] for pair in grp
            ]
            if len(candidate_pairs) > MAX_NODE_PAIRS_PER_PACKET:
                break
            pkt_probe = make_node_packet(active_date, candidate_pairs, evidence_by_id, graph)
            probe_bytes = len(
                json.dumps(pkt_probe, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            )
            if probe_bytes >= MAX_NODE_PACKET_BYTES:
                break
            current_groups += 1

        chunk = [pair for grp in groups[g_idx : g_idx + current_groups] for pair in grp]
        packet = make_node_packet(active_date, chunk, evidence_by_id, graph)
        user_content = json.dumps(packet, ensure_ascii=False, separators=(",", ":"))
        packet_digest = _digest({"active_date": active_date, "prompt_version": EPISODE_NODE_PROMPT_VERSION, "packet": packet})
        packets.append(
            {
                "packet": packet,
                "packet_digest": packet_digest,
                "chunk_pairs": chunk,
                "messages": [
                    {"role": "system", "content": system_content},
                    {"role": "user", "content": user_content},
                ],
            }
        )
        g_idx += current_groups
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


async def _invoke_model(model_call: Any, messages: list[dict], *, max_tokens: int = 16384) -> tuple[str, dict]:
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
    if hasattr(model_call, "last_call_usage"):
        usage = dict(getattr(model_call, "last_call_usage") or {})
    elif hasattr(model_call, "safe_usage"):
        usage = dict(model_call.safe_usage() or {})
    else:
        usage = {}
    return str(raw), usage


def _combine_usage(usages: Sequence[dict]) -> dict[str, int]:
    totals = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    for u in usages:
        for k in totals:
            totals[k] += int(u.get(k) or 0)
    return totals


def _day_source_version_digest(
    connection: sqlite3.Connection,
    *,
    source_namespace: str,
    active_date: str,
) -> str:
    rows = connection.execute(
        "SELECT n.id, n.event_id, n.reported_at, n.matter, n.phase, n.anchors_json "
        "FROM episode_nodes n JOIN events e ON e.id = n.event_id "
        f"WHERE n.source_namespace=? AND n.active_date=? AND {effective_event_status_sql('e')}='active' "
        "ORDER BY n.reported_at, n.id",
        (source_namespace, active_date),
    ).fetchall()
    return _digest(
        {
            "active_date": active_date,
            "prompt_version": EPISODE_NODE_PROMPT_VERSION,
            "nodes": [tuple(r) for r in rows],
        }
    )


def _durable_tables_available(connection: sqlite3.Connection) -> set[str]:
    return {
        str(r[0])
        for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }


def _load_durable_judgments(
    connection: sqlite3.Connection,
    *,
    source_namespace: str,
    active_date: str,
    prompt_version: str,
    source_version_digest: str,
) -> tuple[set[tuple[str, str, str]], set[tuple[str, str]]]:
    """Return exact (target, root, tail) keys judged and definitively separate (target, root) pairs."""
    tables = _durable_tables_available(connection)
    if "episode_node_judgments" not in tables:
        return set(), set()
    rows = connection.execute(
        "SELECT target_node_id, candidate_root_id, expected_tail_id, outcome "
        "FROM episode_node_judgments "
        "WHERE source_namespace=? AND active_date=? AND prompt_version=? AND source_version_digest=?",
        (source_namespace, active_date, prompt_version, source_version_digest),
    ).fetchall()
    exact_keys: set[tuple[str, str, str]] = set()
    separate_roots: set[tuple[str, str]] = set()
    for r in rows:
        t_id = str(r["target_node_id"])
        r_id = str(r["candidate_root_id"])
        tail_id = str(r["expected_tail_id"])
        exact_keys.add((t_id, r_id, tail_id))
        if str(r["outcome"]) in {"separate", "continue"}:
            separate_roots.add((t_id, r_id))
    return exact_keys, separate_roots


def _load_saved_packet_output(
    connection: sqlite3.Connection,
    *,
    source_namespace: str,
    active_date: str,
    prompt_version: str,
    packet_digest: str,
) -> dict[str, Any] | None:
    tables = _durable_tables_available(connection)
    if "episode_node_packet_outputs" not in tables:
        return None
    cols = {str(r["name"]) for r in connection.execute("PRAGMA table_info(episode_node_packet_outputs)").fetchall()}
    has_attempt = "attempt_no" in cols
    select_attempt = "attempt_no" if has_attempt else "1 AS attempt_no"
    order_clause = "ORDER BY attempt_no DESC, created_at DESC" if has_attempt else "ORDER BY created_at DESC"
    rows = connection.execute(
        f"SELECT {select_attempt}, status, raw_content, usage_json FROM episode_node_packet_outputs "
        "WHERE source_namespace=? AND active_date=? AND prompt_version=? AND packet_digest=? "
        f"{order_clause}",
        (source_namespace, active_date, prompt_version, packet_digest),
    ).fetchall()
    if not rows:
        return None
    latest_attempt_no = int(rows[0]["attempt_no"])
    latest_rows = [r for r in rows if int(r["attempt_no"]) == latest_attempt_no]
    statuses = {str(r["status"]) for r in latest_rows}
    for status in ("parsed", "raw_saved", "parse_failed"):
        for r in latest_rows:
            if str(r["status"]) == status:
                return {
                    "attempt_no": latest_attempt_no,
                    "raw_content": str(r["raw_content"]),
                    "usage": json.loads(str(r["usage_json"] or "{}")),
                    "statuses": statuses,
                }
    return None


def _save_packet_output(
    connection: sqlite3.Connection,
    *,
    source_namespace: str,
    active_date: str,
    prompt_version: str,
    packet_digest: str,
    attempt_no: int = 1,
    pair_count: int,
    raw_content: str,
    usage: dict,
    status: str,
    now: str,
) -> None:
    tables = _durable_tables_available(connection)
    if "episode_node_packet_outputs" not in tables:
        return
    cols = {str(r["name"]) for r in connection.execute("PRAGMA table_info(episode_node_packet_outputs)").fetchall()}
    row_id = f"enpo_{_digest([source_namespace, active_date, prompt_version, packet_digest, int(attempt_no), status])[:24]}"
    usage_str = json.dumps(usage or {}, ensure_ascii=False, separators=(",", ":"))
    if "attempt_no" in cols:
        connection.execute(
            "INSERT OR IGNORE INTO episode_node_packet_outputs "
            "(id, source_namespace, active_date, prompt_version, packet_digest, attempt_no, "
            "pair_count, raw_content, usage_json, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                row_id,
                source_namespace,
                active_date,
                prompt_version,
                packet_digest,
                int(attempt_no),
                pair_count,
                raw_content,
                usage_str,
                status,
                now,
            ),
        )
    else:
        connection.execute(
            "INSERT OR IGNORE INTO episode_node_packet_outputs "
            "(id, source_namespace, active_date, prompt_version, packet_digest, "
            "pair_count, raw_content, usage_json, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                row_id,
                source_namespace,
                active_date,
                prompt_version,
                packet_digest,
                pair_count,
                raw_content,
                usage_str,
                status,
                now,
            ),
        )


def _insert_durable_judgment(
    connection: sqlite3.Connection,
    *,
    source_namespace: str,
    active_date: str,
    prompt_version: str,
    target_node_id: str,
    candidate_root_id: str,
    matched_node_id: str,
    expected_tail_id: str,
    source_version_digest: str,
    outcome: str,
    confidence: float,
    reason_codes: Sequence[str],
    basis: str,
    packet_digest: str,
    link_id: str | None,
    now: str,
) -> None:
    tables = _durable_tables_available(connection)
    if "episode_node_judgments" not in tables:
        return
    jid = f"enj_{_digest([source_namespace, active_date, prompt_version, target_node_id, candidate_root_id, expected_tail_id, source_version_digest])[:24]}"
    connection.execute(
        "INSERT OR IGNORE INTO episode_node_judgments "
        "(id, source_namespace, active_date, prompt_version, target_node_id, candidate_root_id, "
        "matched_node_id, expected_tail_id, source_version_digest, outcome, confidence, "
        "reason_codes_json, basis, packet_digest, link_id, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            jid,
            source_namespace,
            active_date,
            prompt_version,
            target_node_id,
            candidate_root_id,
            matched_node_id,
            expected_tail_id,
            source_version_digest,
            outcome,
            float(confidence),
            json.dumps(list(reason_codes), ensure_ascii=False, separators=(",", ":")),
            str(basis or ""),
            packet_digest,
            link_id,
            now,
        ),
    )


def _apply_packet_entries(
    connection: sqlite3.Connection,
    *,
    source_namespace: str,
    active_date: str,
    prompt_version: str,
    source_version_digest: str,
    packet_digest: str,
    entries: list[dict],
    fresh_graph: EpisodeNodeGraph,
    batch_appended_nodes: set[str],
    now: str,
) -> tuple[int, list[dict], list[dict], list[dict]]:
    """Enforce at most 1 continue per target_node_id, attach links, and persist all item judgments."""
    accepted_count = 0
    conflicts: list[dict] = []
    chased_tails: list[dict] = []
    persisted_records: list[dict] = []

    by_target: dict[str, list[dict]] = {}
    for entry in entries:
        by_target.setdefault(entry["target_node_id"], []).append(entry)

    winner_ref_by_target: dict[str, str] = {}
    for target_id, group in by_target.items():
        continuing = [
            e
            for e in group
            if e["judgment"]["outcome"] == "continue"
            and float(e["judgment"]["confidence"]) >= MIN_CONTINUATION_CONFIDENCE
        ]
        if len(continuing) > 1:
            winner = max(
                continuing,
                key=lambda e: (
                    int(str(fresh_graph.nodes[e["expected_tail_id"]].get("phase") or "") not in _TERMINAL_PHASES),
                    float(e["judgment"]["confidence"]),
                    instant(fresh_graph.nodes[e["expected_tail_id"]]["reported_at"]),
                    e["matched_node_id"],
                ),
            )
            winner_ref_by_target[target_id] = winner["ref"]
        elif len(continuing) == 1:
            winner_ref_by_target[target_id] = continuing[0]["ref"]

    ordered_entries = sorted(
        entries,
        key=lambda e: (
            fresh_graph.nodes[e["target_node_id"]]["reported_at"],
            e["target_node_id"],
            e["ref"],
        ),
    )

    for entry in ordered_entries:
        j = dict(entry["judgment"])
        target_id = entry["target_node_id"]
        matched_id = entry["matched_node_id"]
        tail_id = entry["expected_tail_id"]
        root_id = fresh_graph.root(matched_id)
        link_id: str | None = None
        final_outcome = str(j["outcome"])
        final_basis = str(j["basis"])

        if final_outcome == "continue" and float(j["confidence"]) >= MIN_CONTINUATION_CONFIDENCE:
            winner_ref = winner_ref_by_target.get(target_id)
            if winner_ref and winner_ref != entry["ref"]:
                final_outcome = "conflict"
                final_basis = f"同目标竞争冲突（已由{winner_ref}接续）：{final_basis}"
                conflicts.append({"target_node_id": target_id, "reason": "competing_continue_conflict", "ref": entry["ref"]})
            else:
                try:
                    res = attach_node_link(
                        connection,
                        source_namespace=source_namespace,
                        active_date=active_date,
                        matched_node_id=matched_id,
                        expected_tail_id=tail_id,
                        target_node_id=target_id,
                        confidence=j["confidence"],
                        reason_codes=j["reason_codes"],
                        basis=final_basis,
                        proof_digest=entry["proof_digest"],
                        batch_appended_nodes=batch_appended_nodes,
                        graph=fresh_graph,
                        now=now,
                    )
                    link_id = str(res["link_id"])
                    if res["status"] == "attached":
                        accepted_count += 1
                        batch_appended_nodes.add(target_id)
                        if res["chased_from_tail"]:
                            chased_tails.append(
                                {
                                    "target_node_id": target_id,
                                    "from_tail": res["chased_from_tail"],
                                    "to_tail": res["prev_node_id"],
                                }
                            )
                except ValueError as exc:
                    conflicts.append({"target_node_id": target_id, "reason": str(exc)})
                    final_outcome = "conflict"
                    final_basis = f"{exc}：{final_basis}" if final_basis else str(exc)

        _insert_durable_judgment(
            connection,
            source_namespace=source_namespace,
            active_date=active_date,
            prompt_version=prompt_version,
            target_node_id=target_id,
            candidate_root_id=root_id,
            matched_node_id=matched_id,
            expected_tail_id=tail_id,
            source_version_digest=source_version_digest,
            outcome=final_outcome,
            confidence=j["confidence"],
            reason_codes=j["reason_codes"],
            basis=final_basis,
            packet_digest=packet_digest,
            link_id=link_id,
            now=now,
        )
        persisted_records.append(
            {
                "ref": entry["ref"],
                "matched_node_id": matched_id,
                "target_node_id": target_id,
                "outcome": final_outcome,
                "confidence": j["confidence"],
                "reason_codes": j["reason_codes"],
                "basis": final_basis,
            }
        )
    return accepted_count, conflicts, chased_tails, persisted_records


def _write_day_completed_batch(
    connection: sqlite3.Connection,
    *,
    source_namespace: str,
    active_date: str,
    prompt_version: str,
    source_version_digest: str,
    input_digest: str,
    pair_count: int,
    accepted_count: int,
    judgments_records: Sequence[dict],
    chased_tails: Sequence[dict],
    conflicts: Sequence[dict],
    now: str,
    status: str = "completed",
    extra_diagnostics: Mapping[str, Any] | None = None,
) -> None:
    batch_id = f"enrb_{_digest([source_namespace, active_date, prompt_version, input_digest])[:24]}"
    diag_payload: dict[str, Any] = {
        "chased_tails": list(chased_tails),
        "conflicts": list(conflicts),
        "source_version_digest": source_version_digest,
    }
    if extra_diagnostics:
        for k, v in extra_diagnostics.items():
            diag_payload[str(k)] = v
    diag_json = json.dumps(
        diag_payload,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    judgments_json = json.dumps(list(judgments_records), ensure_ascii=False, separators=(",", ":"))
    connection.execute(
        "INSERT OR IGNORE INTO episode_node_review_batches "
        "(id, source_namespace, active_date, prompt_version, input_digest, "
        "pair_count, accepted_count, status, judgments_json, diagnostics_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            batch_id,
            source_namespace,
            active_date,
            prompt_version,
            input_digest,
            pair_count,
            accepted_count,
            status,
            judgments_json,
            diag_json,
            now,
        ),
    )


def _latest_packet_attempt(
    connection: sqlite3.Connection,
    *,
    source_namespace: str,
    active_date: str,
    prompt_version: str,
    packet_digest: str,
) -> dict[str, Any] | None:
    tables = _durable_tables_available(connection)
    if "episode_node_packet_attempts" not in tables:
        return None
    row = connection.execute(
        "SELECT attempt_no, phase, request_dispatched, error_code, usage_json "
        "FROM episode_node_packet_attempts "
        "WHERE source_namespace=? AND active_date=? AND prompt_version=? AND packet_digest=? "
        "ORDER BY attempt_no DESC, created_at DESC, id DESC LIMIT 1",
        (source_namespace, active_date, prompt_version, packet_digest),
    ).fetchone()
    if row is None:
        return None
    return {
        "attempt_no": int(row["attempt_no"]),
        "phase": str(row["phase"]),
        "request_dispatched": bool(row["request_dispatched"]),
        "error_code": str(row["error_code"] or ""),
        "usage": json.loads(str(row["usage_json"] or "{}")),
    }


def _record_packet_attempt(
    connection: sqlite3.Connection,
    *,
    source_namespace: str,
    active_date: str,
    prompt_version: str,
    packet_digest: str,
    attempt_no: int,
    phase: str,
    request_dispatched: bool,
    error_code: str,
    usage: dict,
    now: str,
) -> None:
    tables = _durable_tables_available(connection)
    if "episode_node_packet_attempts" not in tables:
        return
    attempt_id = f"enpa_{_digest([source_namespace, active_date, prompt_version, packet_digest, attempt_no, phase])[:24]}"
    connection.execute(
        "INSERT OR IGNORE INTO episode_node_packet_attempts "
        "(id, source_namespace, active_date, prompt_version, packet_digest, attempt_no, "
        "phase, request_dispatched, error_code, usage_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            attempt_id,
            source_namespace,
            active_date,
            prompt_version,
            packet_digest,
            int(attempt_no),
            phase,
            1 if request_dispatched else 0,
            str(error_code or ""),
            json.dumps(usage or {}, ensure_ascii=False, separators=(",", ":")),
            now,
        ),
    )


def _extract_exception_usage(exc: BaseException, adapter: Any) -> dict:
    raw_usage = getattr(exc, "usage", None)
    if isinstance(raw_usage, dict) and raw_usage:
        return dict(raw_usage)
    last_usage = getattr(adapter, "last_call_usage", None)
    if isinstance(last_usage, dict) and last_usage:
        return dict(last_usage)
    return {}


def _has_known_usage(usage: dict | None) -> bool:
    if not isinstance(usage, dict):
        return False
    return any(int(usage.get(k) or 0) > 0 for k in ("prompt_tokens", "completion_tokens", "total_tokens"))


def _has_reopened_unknown_judgment(
    conn: sqlite3.Connection,
    *,
    source_namespace: str,
    active_date: str,
    source_version_digest: str,
) -> bool:
    tables = _durable_tables_available(conn)
    if "episode_node_judgments" not in tables:
        return False
    rows = conn.execute(
        "SELECT target_node_id, candidate_root_id, expected_tail_id, outcome "
        "FROM episode_node_judgments "
        "WHERE source_namespace=? AND active_date=? AND prompt_version=? AND source_version_digest=?",
        (source_namespace, active_date, EPISODE_NODE_PROMPT_VERSION, source_version_digest),
    ).fetchall()
    if not rows:
        return False
    exact_judged: set[tuple[str, str, str]] = set()
    settled_roots: set[tuple[str, str]] = set()
    unknown_rows: list[tuple[str, str, str]] = []
    for r in rows:
        t_id = str(r["target_node_id"])
        r_id = str(r["candidate_root_id"])
        tail_id = str(r["expected_tail_id"])
        outcome = str(r["outcome"])
        exact_judged.add((t_id, r_id, tail_id))
        if outcome in {"separate", "continue"}:
            settled_roots.add((t_id, r_id))
        elif outcome == "unknown":
            unknown_rows.append((t_id, r_id, tail_id))
    if not unknown_rows:
        return False
    day_graph = EpisodeNodeGraph(conn, source_namespace=source_namespace, up_to_date=active_date)
    for t_id, r_id, expected_tail_id in unknown_rows:
        if t_id not in day_graph.nodes or r_id not in day_graph.nodes:
            continue
        if t_id in day_graph.prev_by_child or (t_id, r_id) in settled_roots:
            continue
        cur_tail = day_graph.tail(r_id)
        if cur_tail == expected_tail_id or cur_tail not in day_graph.nodes:
            continue
        t_node = day_graph.nodes[t_id]
        tail_node = day_graph.nodes[cur_tail]
        if tail_node["event_id"] == t_node["event_id"] or instant(tail_node["reported_at"]) >= instant(t_node["reported_at"]):
            continue
        if (t_id, r_id, cur_tail) not in exact_judged:
            return True
    return False


def _saved_raw_packet_dates(
    connection: sqlite3.Connection,
    *,
    source_namespace: str,
    before_active_date: str | None = None,
    target_active_dates: Sequence[str] | None = None,
) -> set[str]:
    tables = _durable_tables_available(connection)
    if "episode_node_packet_outputs" not in tables:
        return set()
    cols = {str(r["name"]) for r in connection.execute("PRAGMA table_info(episode_node_packet_outputs)").fetchall()}
    attempt_cond = "AND p.attempt_no=o.attempt_no " if "attempt_no" in cols else ""
    clause = "o.source_namespace=? AND o.prompt_version=? AND o.status='raw_saved'"
    params: list[object] = [source_namespace, EPISODE_NODE_PROMPT_VERSION]
    if before_active_date is not None:
        clause += " AND o.active_date<?"
        params.append(before_active_date)
    rows = connection.execute(
        f"SELECT DISTINCT o.active_date FROM episode_node_packet_outputs o "
        f"WHERE {clause} "
        "AND NOT EXISTS ("
        "  SELECT 1 FROM episode_node_packet_outputs p "
        "  WHERE p.source_namespace=o.source_namespace AND p.active_date=o.active_date "
        "    AND p.prompt_version=o.prompt_version AND p.packet_digest=o.packet_digest "
        f"    {attempt_cond}"
        "    AND p.status IN ('parsed', 'parse_failed')"
        ")",
        tuple(params),
    ).fetchall()
    dates = {str(r[0]) for r in rows}
    if target_active_dates is not None:
        dates.intersection_update(target_active_dates)
    return dates


def list_saved_episode_node_packet_dates(
    db_path: str | Path,
    *,
    source_namespace: str = "mainline",
    before_active_date: str | None = None,
    target_active_dates: Sequence[str] | None = None,
) -> tuple[str, ...]:
    """Return active_dates that have saved unparsed episode-node raw packet outputs ready at zero model cost."""
    path = Path(db_path)
    if not path.is_file():
        return ()
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        return tuple(
            sorted(
                _saved_raw_packet_dates(
                    conn,
                    source_namespace=source_namespace,
                    before_active_date=before_active_date,
                    target_active_dates=target_active_dates,
                ),
                reverse=True,
            )
        )


def list_pending_episode_node_dates(
    db_path: str | Path,
    *,
    source_namespace: str = "mainline",
    before_active_date: str | None = None,
    target_active_dates: Sequence[str] | None = None,
) -> tuple[str, ...]:
    """Return active_dates with active episode nodes lacking completion receipt (saved first, then newest first)."""
    path = Path(db_path)
    if not path.is_file():
        return ()
    target_set = None if target_active_dates is None else set(target_active_dates)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        tables = _durable_tables_available(conn)
        if "episode_nodes" not in tables or "episode_node_review_batches" not in tables:
            return ()
        clause = f"n.source_namespace=? AND {effective_event_status_sql('e')}='active'"
        params: list[object] = [source_namespace]
        if before_active_date is not None:
            clause += " AND n.active_date<?"
            params.append(before_active_date)
        node_dates = [
            str(r[0])
            for r in conn.execute(
                "SELECT DISTINCT n.active_date FROM episode_nodes n "
                "JOIN events e ON e.id = n.event_id "
                f"WHERE {clause} ORDER BY n.active_date DESC",
                tuple(params),
            ).fetchall()
        ]
        if target_set is not None:
            node_dates = [d for d in node_dates if d in target_set]
        if not node_dates:
            return ()

        completed_dates: set[str] = set()
        batch_rows = conn.execute(
            "SELECT active_date, prompt_version, diagnostics_json "
            "FROM episode_node_review_batches "
            "WHERE source_namespace=? AND status IN ('completed', 'empty')",
            (source_namespace,),
        ).fetchall()
        diag_digest_by_v2: dict[str, set[str]] = {}
        direct_clean_digests_by_day: dict[str, set[str]] = {}
        for row in batch_rows:
            day = str(row["active_date"])
            pv = str(row["prompt_version"])
            if pv == LEGACY_EPISODE_NODE_PROMPT_VERSION:
                completed_dates.add(day)
            elif pv == EPISODE_NODE_PROMPT_VERSION:
                diag = json.loads(str(row["diagnostics_json"] or "{}"))
                diag_digest_by_v2.setdefault(day, set()).add(str(diag.get("source_version_digest") or ""))
            elif pv == "formal-day-nodes-direct-v1":
                diag = json.loads(str(row["diagnostics_json"] or "{}"))
                uncertain = diag.get("uncertain_node_ids") or []
                if not uncertain:
                    direct_clean_digests_by_day.setdefault(day, set()).add(str(diag.get("source_version_digest") or ""))

        pending: list[str] = []
        for day in node_dates:
            if day in completed_dates:
                continue
            cur_digest = _day_source_version_digest(conn, source_namespace=source_namespace, active_date=day)
            if day in diag_digest_by_v2:
                if (
                    (cur_digest in diag_digest_by_v2[day] or "" in diag_digest_by_v2[day])
                    and not _has_reopened_unknown_judgment(
                        conn,
                        source_namespace=source_namespace,
                        active_date=day,
                        source_version_digest=cur_digest,
                    )
                ):
                    continue
            if day in direct_clean_digests_by_day:
                if (
                    cur_digest in direct_clean_digests_by_day[day]
                    and not _has_reopened_unknown_judgment(
                        conn,
                        source_namespace=source_namespace,
                        active_date=day,
                        source_version_digest=cur_digest,
                    )
                ):
                    continue
            pending.append(day)

        saved_dates = _saved_raw_packet_dates(
            conn,
            source_namespace=source_namespace,
            before_active_date=before_active_date,
            target_active_dates=pending,
        )
        # Saved outputs first, then newest active dates descending (recent 1-3 days guaranteed first).
        return tuple(sorted(pending, key=lambda d: (d not in saved_dates, -int(d.replace("-", "")))))


def read_episode_node_progress(
    db_path: str | Path,
    *,
    source_namespace: str = "mainline",
    before_active_date: str | None = None,
) -> dict[str, Any]:
    """Read-only status summary for independent episode-node continuation progress."""
    path = Path(db_path)
    if not path.is_file():
        return {"status": "unavailable"}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        tables = _durable_tables_available(conn)
        if "episode_nodes" not in tables:
            return {"status": "unavailable"}
        clause = f"n.source_namespace=? AND {effective_event_status_sql('e')}='active'"
        params: list[object] = [source_namespace]
        if before_active_date is not None:
            clause += " AND n.active_date<?"
            params.append(before_active_date)
        all_days = [
            str(r[0])
            for r in conn.execute(
                "SELECT DISTINCT n.active_date FROM episode_nodes n "
                "JOIN events e ON e.id = n.event_id "
                f"WHERE {clause} ORDER BY n.active_date DESC",
                tuple(params),
            ).fetchall()
        ]
    pending = list_pending_episode_node_dates(
        db_path, source_namespace=source_namespace, before_active_date=before_active_date
    )
    saved = list_saved_episode_node_packet_dates(
        db_path, source_namespace=source_namespace, before_active_date=before_active_date
    )
    return {
        "status": "pending" if pending else ("complete" if all_days else "not_started"),
        "prompt_version": EPISODE_NODE_PROMPT_VERSION,
        "total_node_days": len(all_days),
        "completed_count": len(all_days) - len(pending),
        "pending_count": len(pending),
        "pending_dates": list(pending),
        "saved_raw_dates": list(saved),
    }


async def run_episode_node_continuation(
    store: Any,
    *,
    active_date: str,
    source: Any,
    source_namespace: str = "mainline",
    model_call: Any = None,
    scorer: Any = None,
    max_model_calls: int = 1,
    explicit_retry: bool = False,
) -> dict[str, Any]:
    """Run incremental per-batch episode-node continuation review for one completed active_date."""
    with closing(store._connect()) as connection:
        count_row = connection.execute(
            "SELECT COUNT(*) FROM episode_nodes n "
            "JOIN events e ON e.id = n.event_id "
            f"WHERE n.source_namespace=? AND n.active_date=? AND {effective_event_status_sql('e')}='active'",
            (source_namespace, active_date),
        ).fetchone()
        active_day_nodes = int(count_row[0]) if count_row is not None else 0
        if active_day_nodes == 0:
            return {"status": "no_nodes", "model_call_count": 0, "unknown_call_count": 0, "accepted_count": 0, "usage": {}}
        source_version_digest = _day_source_version_digest(
            connection, source_namespace=source_namespace, active_date=active_date
        )

    # 1. Deterministic exact entity-ID auto-linking first (0 model calls, updates graph before scoring).
    det_accepted = 0
    det_chased: list[dict] = []
    det_conflicts: list[dict] = []
    with closing(store._connect()) as connection:
        det_matches, det_graph = find_deterministic_entity_links(
            connection,
            source,
            active_date=active_date,
            source_namespace=source_namespace,
        )
        if det_matches:
            connection.execute("BEGIN IMMEDIATE")
            try:
                now = datetime.now(timezone.utc).isoformat()
                batch_appended: set[str] = set()
                for m in det_matches:
                    proof_digest = _digest(
                        {
                            "mode": "deterministic_entity_id",
                            "target": m["target_node_id"],
                            "matched": m["matched_node_id"],
                            "entity_kind": m["entity_kind"],
                            "entity_id": m["entity_id"],
                        }
                    )
                    basis = f"确定性工具回执实体一致（{m['tool_family']}:{m['entity_kind']}={m['entity_id']}）"
                    link_id: str | None = None
                    outcome = "continue"
                    try:
                        res = attach_node_link(
                            connection,
                            source_namespace=source_namespace,
                            active_date=active_date,
                            matched_node_id=m["matched_node_id"],
                            expected_tail_id=m["expected_tail_id"],
                            target_node_id=m["target_node_id"],
                            confidence=1.0,
                            reason_codes=["deterministic_entity_id"],
                            basis=basis,
                            proof_digest=proof_digest,
                            batch_appended_nodes=batch_appended,
                            graph=det_graph,
                            now=now,
                        )
                        link_id = str(res["link_id"])
                        if res["status"] == "attached":
                            det_accepted += 1
                            batch_appended.add(m["target_node_id"])
                            if res["chased_from_tail"]:
                                det_chased.append(
                                    {
                                        "target_node_id": m["target_node_id"],
                                        "from_tail": res["chased_from_tail"],
                                        "to_tail": res["prev_node_id"],
                                    }
                                )
                    except ValueError as exc:
                        outcome = "conflict"
                        det_conflicts.append({"target_node_id": m["target_node_id"], "reason": str(exc)})
                    _insert_durable_judgment(
                        connection,
                        source_namespace=source_namespace,
                        active_date=active_date,
                        prompt_version=EPISODE_NODE_PROMPT_VERSION,
                        target_node_id=m["target_node_id"],
                        candidate_root_id=m["candidate_root_id"],
                        matched_node_id=m["matched_node_id"],
                        expected_tail_id=m["expected_tail_id"],
                        source_version_digest=source_version_digest,
                        outcome=outcome,
                        confidence=1.0,
                        reason_codes=["deterministic_entity_id"],
                        basis=basis,
                        packet_digest="deterministic_entity_id",
                        link_id=link_id,
                        now=now,
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    active_scorer = scorer if scorer is not None else _default_local_scorer()
    if active_scorer is None:
        return {
            "status": "scorer_unavailable",
            "model_call_count": 0,
            "unknown_call_count": 0,
            "accepted_count": det_accepted,
            "deterministic_link_count": det_accepted,
            "usage": {},
        }

    with closing(store._connect()) as connection:
        all_pairs, evidence_by_id, graph = nominate_day_node_pairs(
            connection,
            source,
            active_date=active_date,
            source_namespace=source_namespace,
            scorer=active_scorer,
        )
        exact_judged, separate_roots = _load_durable_judgments(
            connection,
            source_namespace=source_namespace,
            active_date=active_date,
            prompt_version=EPISODE_NODE_PROMPT_VERSION,
            source_version_digest=source_version_digest,
        )

    day_input_digest = _digest(
        {
            "active_date": active_date,
            "prompt_version": EPISODE_NODE_PROMPT_VERSION,
            "source_version_digest": source_version_digest,
            "pairs": [(graph.root(m), m, t, target) for m, t, target in all_pairs],
        }
    )

    if not all_pairs:
        if det_accepted > 0:
            now = datetime.now(timezone.utc).isoformat()
            with closing(store._connect()) as connection:
                connection.execute("BEGIN IMMEDIATE")
                _write_day_completed_batch(
                    connection,
                    source_namespace=source_namespace,
                    active_date=active_date,
                    prompt_version=EPISODE_NODE_PROMPT_VERSION,
                    source_version_digest=source_version_digest,
                    input_digest=day_input_digest,
                    pair_count=det_accepted,
                    accepted_count=det_accepted,
                    judgments_records=[],
                    chased_tails=det_chased,
                    conflicts=det_conflicts,
                    now=now,
                )
                connection.commit()
            return {
                "status": "completed",
                "pair_count": det_accepted,
                "accepted_count": det_accepted,
                "deterministic_link_count": det_accepted,
                "chased_tails": det_chased,
                "conflicts": det_conflicts,
                "remaining_pair_count": 0,
                "model_call_count": 0,
                "unknown_call_count": 0,
                "usage": {},
            }
        now = datetime.now(timezone.utc).isoformat()
        with closing(store._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            _write_day_completed_batch(
                connection,
                source_namespace=source_namespace,
                active_date=active_date,
                prompt_version=EPISODE_NODE_PROMPT_VERSION,
                source_version_digest=source_version_digest,
                input_digest=day_input_digest,
                pair_count=0,
                accepted_count=0,
                judgments_records=[],
                chased_tails=[],
                conflicts=[],
                now=now,
                status="empty",
            )
            connection.commit()
        return {
            "status": "no_pairs",
            "model_call_count": 0,
            "unknown_call_count": 0,
            "accepted_count": 0,
            "deterministic_link_count": 0,
            "usage": {},
        }

    with closing(store._connect()) as connection:
        existing = connection.execute(
            "SELECT status, pair_count, accepted_count FROM episode_node_review_batches "
            "WHERE source_namespace=? AND active_date=? AND prompt_version=? AND input_digest=?",
            (source_namespace, active_date, EPISODE_NODE_PROMPT_VERSION, day_input_digest),
        ).fetchone()
        if existing is not None and str(existing["status"]) in {"completed", "empty"}:
            return {
                "status": "cached",
                "cached_status": str(existing["status"]),
                "pair_count": int(existing["pair_count"]),
                "accepted_count": int(existing["accepted_count"]),
                "remaining_pair_count": 0,
                "model_call_count": 0,
                "unknown_call_count": 0,
                "usage": {},
            }

    pending_pairs = [
        (m, t, target)
        for m, t, target in all_pairs
        if (target, graph.root(m), t) not in exact_judged
        and (target, graph.root(m)) not in separate_roots
    ]

    if not pending_pairs:
        now = datetime.now(timezone.utc).isoformat()
        with closing(store._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            _write_day_completed_batch(
                connection,
                source_namespace=source_namespace,
                active_date=active_date,
                prompt_version=EPISODE_NODE_PROMPT_VERSION,
                source_version_digest=source_version_digest,
                input_digest=day_input_digest,
                pair_count=len(all_pairs) + det_accepted,
                accepted_count=det_accepted,
                judgments_records=[],
                chased_tails=det_chased,
                conflicts=det_conflicts,
                now=now,
            )
            connection.commit()
        return {
            "status": "completed" if det_accepted > 0 else "cached",
            "pair_count": det_accepted if det_accepted > 0 else len(all_pairs),
            "accepted_count": det_accepted,
            "deterministic_link_count": det_accepted,
            "remaining_pair_count": 0,
            "model_call_count": 0,
            "unknown_call_count": 0,
            "usage": {},
        }

    packets = build_node_review_packets(active_date, pending_pairs, evidence_by_id, graph)
    if model_call is None and max_model_calls > 0:
        from .day_settlement_experiment import FlashDaySettlementModelAdapter

        adapter = FlashDaySettlementModelAdapter(
            usage_tag="memory_v2_episode_node_continuation",
            authority_source=source,
        )
    else:
        adapter = model_call

    usages: list[dict] = []
    call_count = 0
    unknown_call_count = 0
    recovered_packets = 0
    processed_pairs = 0
    accepted_count = det_accepted
    conflicts: list[dict] = list(det_conflicts)
    chased_tails: list[dict] = list(det_chased)
    all_persisted_records: list[dict] = []
    resolved_packets = 0

    for pkt in packets:
        expected_refs = list(pkt["packet"]["pairs"].keys())
        packet_digest = pkt["packet_digest"]
        with closing(store._connect()) as connection:
            saved = _load_saved_packet_output(
                connection,
                source_namespace=source_namespace,
                active_date=active_date,
                prompt_version=EPISODE_NODE_PROMPT_VERSION,
                packet_digest=packet_digest,
            )
            latest_attempt = _latest_packet_attempt(
                connection,
                source_namespace=source_namespace,
                active_date=active_date,
                prompt_version=EPISODE_NODE_PROMPT_VERSION,
                packet_digest=packet_digest,
            )

        need_model_call = True
        parsed: dict[str, dict] | None = None
        raw_content = ""
        call_usage: dict = {}
        attempt_no = max(
            int(saved["attempt_no"]) if saved is not None else 0,
            int(latest_attempt["attempt_no"]) if latest_attempt is not None else 0,
        )

        if saved is not None:
            try:
                parsed = parse_node_judgments(saved["raw_content"], expected_refs)
            except ValueError as exc:
                if "parse_failed" not in saved["statuses"]:
                    now_fail = datetime.now(timezone.utc).isoformat()
                    with closing(store._connect()) as connection:
                        connection.execute("BEGIN IMMEDIATE")
                        _save_packet_output(
                            connection,
                            source_namespace=source_namespace,
                            active_date=active_date,
                            prompt_version=EPISODE_NODE_PROMPT_VERSION,
                            packet_digest=packet_digest,
                            attempt_no=saved["attempt_no"],
                            pair_count=len(expected_refs),
                            raw_content=saved["raw_content"],
                            usage=saved["usage"],
                            status="parse_failed",
                            now=now_fail,
                        )
                        connection.commit()
                if not explicit_retry:
                    remaining_pairs = sum(len(p["chunk_pairs"]) for p in packets[resolved_packets:])
                    combined_usage = (
                        dict(adapter.safe_usage() or {})
                        if model_call is None and adapter is not None and hasattr(adapter, "safe_usage")
                        else _combine_usage(usages)
                    )
                    return {
                        "status": "attention_required",
                        "error_code": "parse_failed_retry_required",
                        "parse_error_code": str(exc),
                        "pair_count": processed_pairs + det_accepted,
                        "accepted_count": accepted_count,
                        "deterministic_link_count": det_accepted,
                        "recovered_packet_count": recovered_packets,
                        "remaining_pair_count": remaining_pairs,
                        "chased_tails": chased_tails,
                        "conflicts": conflicts,
                        "model_call_count": call_count,
                        "unknown_call_count": unknown_call_count,
                        "usage": combined_usage,
                    }
            else:
                raw_content = saved["raw_content"]
                call_usage = saved["usage"]
                attempt_no = saved["attempt_no"]
                recovered_packets += 1
                need_model_call = False

        if need_model_call:
            if (
                saved is None
                and latest_attempt is not None
                and latest_attempt["phase"] in {"dispatched", "dispatch_unknown"}
                and not explicit_retry
            ):
                remaining_pairs = sum(len(p["chunk_pairs"]) for p in packets[resolved_packets:])
                combined_usage = (
                    dict(adapter.safe_usage() or {})
                    if model_call is None and adapter is not None and hasattr(adapter, "safe_usage")
                    else _combine_usage(usages)
                )
                return {
                    "status": "attention_required",
                    "error_code": "request_already_dispatched",
                    "pair_count": processed_pairs + det_accepted,
                    "accepted_count": accepted_count,
                    "deterministic_link_count": det_accepted,
                    "recovered_packet_count": recovered_packets,
                    "remaining_pair_count": remaining_pairs,
                    "chased_tails": chased_tails,
                    "conflicts": conflicts,
                    "model_call_count": call_count,
                    "unknown_call_count": unknown_call_count,
                    "usage": combined_usage,
                }
            if call_count >= max_model_calls:
                break
            attempt_no = attempt_no + 1
            now_dispatch = datetime.now(timezone.utc).isoformat()
            with closing(store._connect()) as connection:
                connection.execute("BEGIN IMMEDIATE")
                _record_packet_attempt(
                    connection,
                    source_namespace=source_namespace,
                    active_date=active_date,
                    prompt_version=EPISODE_NODE_PROMPT_VERSION,
                    packet_digest=packet_digest,
                    attempt_no=attempt_no,
                    phase="dispatched",
                    request_dispatched=True,
                    error_code="",
                    usage={},
                    now=now_dispatch,
                )
                connection.commit()

            try:
                raw_content, call_usage = await _invoke_model(adapter, pkt["messages"])
            except Exception as exc:
                raw_dispatched = getattr(exc, "request_dispatched", None)
                was_dispatched = raw_dispatched is not False
                avail_usage = _extract_exception_usage(exc, adapter)
                if avail_usage:
                    usages.append(avail_usage)
                if was_dispatched:
                    call_count += 1
                    if not _has_known_usage(avail_usage):
                        unknown_call_count += 1
                    phase = "dispatch_unknown"
                    out_status = "dispatch_unknown"
                else:
                    phase = "provider_error"
                    out_status = "provider_error"
                now_err = datetime.now(timezone.utc).isoformat()
                with closing(store._connect()) as connection:
                    connection.execute("BEGIN IMMEDIATE")
                    _record_packet_attempt(
                        connection,
                        source_namespace=source_namespace,
                        active_date=active_date,
                        prompt_version=EPISODE_NODE_PROMPT_VERSION,
                        packet_digest=packet_digest,
                        attempt_no=attempt_no,
                        phase=phase,
                        request_dispatched=was_dispatched,
                        error_code=type(exc).__name__,
                        usage=avail_usage,
                        now=now_err,
                    )
                    connection.commit()
                remaining_pairs = sum(len(p["chunk_pairs"]) for p in packets[resolved_packets:])
                combined_usage = (
                    dict(adapter.safe_usage() or {})
                    if model_call is None and adapter is not None and hasattr(adapter, "safe_usage")
                    else _combine_usage(usages)
                )
                return {
                    "status": out_status,
                    "error_code": type(exc).__name__,
                    "request_dispatched": was_dispatched,
                    "pair_count": processed_pairs + det_accepted,
                    "accepted_count": accepted_count,
                    "deterministic_link_count": det_accepted,
                    "recovered_packet_count": recovered_packets,
                    "remaining_pair_count": remaining_pairs,
                    "chased_tails": chased_tails,
                    "conflicts": conflicts,
                    "model_call_count": call_count,
                    "unknown_call_count": unknown_call_count,
                    "usage": combined_usage,
                }

            call_count += 1
            if not _has_known_usage(call_usage):
                unknown_call_count += 1
            if call_usage:
                usages.append(call_usage)
            now_save = datetime.now(timezone.utc).isoformat()
            with closing(store._connect()) as connection:
                connection.execute("BEGIN IMMEDIATE")
                _save_packet_output(
                    connection,
                    source_namespace=source_namespace,
                    active_date=active_date,
                    prompt_version=EPISODE_NODE_PROMPT_VERSION,
                    packet_digest=packet_digest,
                    attempt_no=attempt_no,
                    pair_count=len(expected_refs),
                    raw_content=raw_content,
                    usage=call_usage,
                    status="raw_saved",
                    now=now_save,
                )
                _record_packet_attempt(
                    connection,
                    source_namespace=source_namespace,
                    active_date=active_date,
                    prompt_version=EPISODE_NODE_PROMPT_VERSION,
                    packet_digest=packet_digest,
                    attempt_no=attempt_no,
                    phase="returned",
                    request_dispatched=True,
                    error_code="",
                    usage=call_usage,
                    now=now_save,
                )
                connection.commit()

            try:
                parsed = parse_node_judgments(raw_content, expected_refs)
            except ValueError as exc:
                now_fail = datetime.now(timezone.utc).isoformat()
                with closing(store._connect()) as connection:
                    connection.execute("BEGIN IMMEDIATE")
                    _save_packet_output(
                        connection,
                        source_namespace=source_namespace,
                        active_date=active_date,
                        prompt_version=EPISODE_NODE_PROMPT_VERSION,
                        packet_digest=packet_digest,
                        attempt_no=attempt_no,
                        pair_count=len(expected_refs),
                        raw_content=raw_content,
                        usage=call_usage,
                        status="parse_failed",
                        now=now_fail,
                    )
                    connection.commit()
                remaining_pairs = sum(len(p["chunk_pairs"]) for p in packets[resolved_packets:])
                combined_usage = (
                    dict(adapter.safe_usage() or {})
                    if model_call is None and adapter is not None and hasattr(adapter, "safe_usage")
                    else _combine_usage(usages)
                )
                return {
                    "status": "parse_failed",
                    "error_code": str(exc),
                    "pair_count": processed_pairs + det_accepted,
                    "accepted_count": accepted_count,
                    "deterministic_link_count": det_accepted,
                    "recovered_packet_count": recovered_packets,
                    "remaining_pair_count": remaining_pairs,
                    "chased_tails": chased_tails,
                    "conflicts": conflicts,
                    "model_call_count": call_count,
                    "unknown_call_count": unknown_call_count,
                    "usage": combined_usage,
                }

        proof_digest = _digest([pkt["packet"], parsed])
        entries = [
            {
                "ref": ref,
                "matched_node_id": matched_id,
                "expected_tail_id": expected_tail_id,
                "target_node_id": target_id,
                "proof_digest": proof_digest,
                "judgment": parsed[ref],
            }
            for ref, (matched_id, expected_tail_id, target_id) in zip(expected_refs, pkt["chunk_pairs"])
        ]

        now_commit = datetime.now(timezone.utc).isoformat()
        with closing(store._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                fresh_graph = EpisodeNodeGraph(
                    connection, source_namespace=source_namespace, up_to_date=active_date
                )
                batch_appended_nodes: set[str] = set()
                pkt_acc, pkt_conf, pkt_chased, pkt_recs = _apply_packet_entries(
                    connection,
                    source_namespace=source_namespace,
                    active_date=active_date,
                    prompt_version=EPISODE_NODE_PROMPT_VERSION,
                    source_version_digest=source_version_digest,
                    packet_digest=packet_digest,
                    entries=entries,
                    fresh_graph=fresh_graph,
                    batch_appended_nodes=batch_appended_nodes,
                    now=now_commit,
                )
                _save_packet_output(
                    connection,
                    source_namespace=source_namespace,
                    active_date=active_date,
                    prompt_version=EPISODE_NODE_PROMPT_VERSION,
                    packet_digest=packet_digest,
                    attempt_no=attempt_no,
                    pair_count=len(expected_refs),
                    raw_content=raw_content,
                    usage=call_usage,
                    status="parsed",
                    now=now_commit,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

        accepted_count += pkt_acc
        conflicts.extend(pkt_conf)
        chased_tails.extend(pkt_chased)
        all_persisted_records.extend(pkt_recs)
        processed_pairs += len(entries)
        resolved_packets += 1

    remaining_pairs = sum(len(pkt["chunk_pairs"]) for pkt in packets[resolved_packets:])
    all_packets_judged = resolved_packets == len(packets)
    if all_packets_judged:
        now_done = datetime.now(timezone.utc).isoformat()
        with closing(store._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                j_rows = connection.execute(
                    "SELECT target_node_id, matched_node_id, outcome, confidence, reason_codes_json, basis, link_id "
                    "FROM episode_node_judgments "
                    "WHERE source_namespace=? AND active_date=? AND prompt_version=? AND source_version_digest=? "
                    "ORDER BY created_at, id",
                    (source_namespace, active_date, EPISODE_NODE_PROMPT_VERSION, source_version_digest),
                ).fetchall()
                if j_rows:
                    full_records = [
                        {
                            "matched_node_id": str(r["matched_node_id"]),
                            "target_node_id": str(r["target_node_id"]),
                            "outcome": str(r["outcome"]),
                            "confidence": float(r["confidence"]),
                            "reason_codes": json.loads(str(r["reason_codes_json"] or "[]")),
                            "basis": str(r["basis"] or ""),
                        }
                        for r in j_rows
                    ]
                    total_accepted = sum(1 for r in j_rows if str(r["outcome"]) == "continue" and r["link_id"])
                    total_pairs = len(j_rows)
                else:
                    full_records = all_persisted_records
                    total_accepted = accepted_count
                    total_pairs = len(all_pairs) + det_accepted
                _write_day_completed_batch(
                    connection,
                    source_namespace=source_namespace,
                    active_date=active_date,
                    prompt_version=EPISODE_NODE_PROMPT_VERSION,
                    source_version_digest=source_version_digest,
                    input_digest=day_input_digest,
                    pair_count=total_pairs,
                    accepted_count=total_accepted,
                    judgments_records=full_records,
                    chased_tails=chased_tails,
                    conflicts=conflicts,
                    now=now_done,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    if resolved_packets == 0 and det_accepted == 0 and max_model_calls <= 0:
        return {
            "status": "budget_exhausted",
            "pair_count": len(pending_pairs),
            "accepted_count": 0,
            "remaining_pair_count": remaining_pairs,
            "model_call_count": 0,
            "unknown_call_count": unknown_call_count,
            "usage": {},
        }

    combined_usage = (
        dict(adapter.safe_usage() or {})
        if model_call is None and adapter is not None and hasattr(adapter, "safe_usage")
        else _combine_usage(usages)
    )
    return {
        "status": "completed" if all_packets_judged else "partial",
        "pair_count": processed_pairs + det_accepted,
        "accepted_count": accepted_count,
        "deterministic_link_count": det_accepted,
        "recovered_packet_count": recovered_packets,
        "remaining_pair_count": remaining_pairs,
        "chased_tails": chased_tails,
        "conflicts": conflicts,
        "model_call_count": call_count,
        "unknown_call_count": unknown_call_count,
        "usage": combined_usage,
    }
