"""Extract source-bound episode nodes alongside formal box summaries."""
from __future__ import annotations

from hashlib import sha256

from .day_settlement_checkpoint import _digest
from .formal_box_parts import canonical_part, locations

VALID_ACTORS = ("human", "k", "other")
VALID_PHASES = ("计划", "开始", "进展", "取消", "结束", "更正", "回顾")

NODE_GUIDANCE = """
四、事情进展（nodes）
节点用来接续同一件事。摘要照常写，节点只标事项和原话位置。每盒先找人类伙伴亲自报告的状态、改口、行动和具体计划，再找K实际做的事。保留夹在闲聊中的事实。单次操作、闲聊、日常提醒和打趣留在摘要。没有值得继续跟进的事填 []。
每条只标一件事。能分别追问进展的对象分开列，特别是原因与因此改动的安排、已经发生的事与将来可能做的事。例如“包裹好像丢了，取消今晚安装”对应包裹下落、安装预约两条。同一件事先开玩笑后澄清，用更正一条保留两段。
actor 是主体。refs 取当事人自己的完整意思或执行回执的本盒编号，包含对象、条件、时间、否定或猜测。context_refs 放读懂这句话必需的前文编号，包括先前说法和对方的问题，其余填 []。matter 用简短名词标出具体对象，phase 标这一步，预计或打算做的事属计划。
"""


def node_schema() -> dict:
    """JSON schema fragment for the optional/standard ``nodes`` array on each box."""
    ref_list = {"type": "array", "items": {"type": "string"}}
    fields = {
        "actor": {"type": "string", "enum": list(VALID_ACTORS)},
        "refs": ref_list,
        "context_refs": {"type": "array", "items": {"type": "string"}},
        "matter": {"type": "string"},
        "phase": {"type": "string", "enum": list(VALID_PHASES)},
    }
    return {
        "type": "array",
        "items": {
            "type": "object",
            "properties": fields,
            "required": list(fields),
            "additionalProperties": False,
        },
    }


def _proposal(data: object, owned: set[str], segments: dict[str, dict], corrections: tuple | list) -> dict:
    if not isinstance(data, dict):
        raise ValueError("node_type")
    matter_raw = data.get("matter")
    if not isinstance(matter_raw, str) or not matter_raw.strip():
        raise ValueError("missing_matter")
    actor_raw = data.get("actor")
    if not isinstance(actor_raw, str) or not actor_raw.strip():
        raise ValueError("missing_actor")
    phase_raw = data.get("phase")
    if not isinstance(phase_raw, str):
        raise ValueError("missing_phase")
    actor = actor_raw.strip()
    if actor not in VALID_ACTORS:
        raise ValueError("actor")
    matter = matter_raw.strip()
    phase_clean = phase_raw.strip()
    # Unknown phase labels keep their verified sources without blocking the node.
    phase = phase_clean if phase_clean in VALID_PHASES else ""

    refs = data.get("refs")
    if not isinstance(refs, list) or not refs or not all(isinstance(r, str) for r in refs):
        raise ValueError("refs")
    direct = {canonical_part(ref.strip()) for ref in refs}
    context = data.get("context_refs", [])
    if not isinstance(context, list) or not all(isinstance(r, str) for r in context):
        raise ValueError("context_refs")
    if not direct <= owned or not direct <= segments.keys():
        raise ValueError("outside_box")
    if any(segments[r]["span_end"] <= segments[r]["span_start"] for r in direct):
        raise ValueError("empty_span")

    wanted = set(direct)
    supplemental = {canonical_part(ref.strip()) for ref in context} - direct
    usable = {
        r
        for r in (supplemental & owned & segments.keys())
        if segments[r]["span_end"] > segments[r]["span_start"]
    }
    omitted = len(supplemental - usable)
    wanted.update(usable)

    # Honour a verified within-box correction even if one side was omitted.
    for pair in corrections:
        after = canonical_part(pair["later_part"])
        before = canonical_part(pair["earlier_part"])
        if {after, before} & wanted:
            if not {after, before} <= (owned & segments.keys()):
                raise ValueError("correction_source")
            if any(segments[r]["span_end"] <= segments[r]["span_start"] for r in (before, after)):
                raise ValueError("empty_span")
            wanted.update((before, after))

    ordered = sorted(((segments[r], r in direct) for r in wanted), key=lambda pair: pair[0]["order"])
    primary = [(seg, is_d) for seg, is_d in ordered if is_d]
    if ordered[-1][0]["order"] > primary[-1][0]["order"]:
        raise ValueError("later_context")

    roles = {seg["speaker"] for seg, _ in primary}
    speaker = {"human": "user", "k": "assistant"}.get(actor)
    evidence = (
        "own"
        if roles == {speaker}
        else "receipt"
        if roles == {"event"}
        else "mixed"
        if len(roles) > 1
        else "relayed"
    )
    digest_key = _digest(
        {
            "node": {"matter": matter, "actor": actor, "phase": phase or None},
            "parts": [
                (seg["message_id"], seg["span_digest"], seg["span_start"], is_d)
                for seg, is_d in ordered
            ],
        }
    )
    anchors = [
        {
            "message_id": seg["message_id"],
            "span_start": seg["span_start"],
            "span_end": seg["span_end"],
            "span_digest": seg["span_digest"],
            "speaker": seg["speaker"],
            "reported_at": seg["reported_at"],
            "direct": bool(is_d),
        }
        for seg, is_d in ordered
    ]
    return {
        "matter": matter,
        "actor": actor,
        "phase": phase,
        "local_id": digest_key,
        "anchors": anchors,
        "evidence": evidence,
        "omitted_context": omitted,
        "reported_at": primary[-1][0]["reported_at"],
    }


def extract_box_nodes(
    returned_boxes: dict[str, dict],
    rows: tuple | list,
    groups: dict,
) -> tuple[dict[str, list[dict]], dict[str, list[dict]]]:
    """Validate optional ``nodes`` per box with single-node fault isolation."""
    expected = {box["box_id"]: box for box in groups["boxes"]}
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

    valid_by_box: dict[str, list[dict]] = {}
    dropped_by_box: dict[str, list[dict]] = {}
    for box_id, group in expected.items():
        box_raw = returned_boxes.get(box_id) or {}
        if "nodes" not in box_raw:
            continue
        raw_items = box_raw["nodes"]
        if not isinstance(raw_items, list):
            dropped_by_box[box_id] = [{"reason": "node_array", "matter": ""}]
            continue
        owned = set(group["owned_part_refs"])
        corrections = group.get("corrections") or ()
        by_key: dict[str, dict] = {}
        dropped: list[dict] = []
        for item in raw_items:
            try:
                node = _proposal(item, owned, segments, corrections)
            except ValueError as exc:
                dropped.append(
                    {
                        "reason": str(exc),
                        "matter": str(item.get("matter", ""))[:80] if isinstance(item, dict) else "",
                    }
                )
                continue
            if node["local_id"] in by_key:
                dropped.append({"reason": "duplicate", "matter": node["matter"][:80]})
                continue
            by_key[node["local_id"]] = node
        if by_key:
            valid_by_box[box_id] = list(by_key.values())
        if dropped:
            dropped_by_box[box_id] = dropped
    return valid_by_box, dropped_by_box


def verify_node_sources(anchors: list[dict] | tuple[dict, ...], messages_by_id: dict) -> bool:
    """Verify every bound span matches the live source message bytes and role."""
    if not anchors:
        return False
    for anchor in anchors:
        row = messages_by_id.get(anchor["message_id"])
        if row is None or (row.role, row.timestamp) != (anchor["speaker"], anchor["reported_at"]):
            return False
        start, end = int(anchor["span_start"]), int(anchor["span_end"])
        if not 0 <= start < end <= len(row.content):
            return False
        part = row.content[start:end]
        if sha256(part.encode("utf-8")).hexdigest() != anchor["span_digest"]:
            return False
    return True


def source_view(anchors: list[dict] | tuple[dict, ...], messages_by_id: dict) -> tuple[tuple[bool, str, str], ...]:
    """Return verified dialogue excerpts grouped by anchor order."""
    if not verify_node_sources(anchors, messages_by_id):
        return ()
    result = []
    for anchor in anchors:
        row = messages_by_id[anchor["message_id"]]
        if row.role not in ("user", "assistant") or getattr(row, "event_type", ""):
            continue
        text = row.content[int(anchor["span_start"]):int(anchor["span_end"])]
        result.append((bool(anchor["direct"]), row.role, text))
    return tuple(result)


def speaker_text(anchors: list[dict] | tuple[dict, ...], messages_by_id: dict) -> str:
    """Render chat evidence from verified spans only, keeping each speaker visible."""
    names = {"user": "人类伙伴", "assistant": "K"}
    parts: list[list] = []
    for direct, role, text in source_view(anchors, messages_by_id):
        label = names.get(role)
        if not label:
            continue
        if parts and parts[-1][:2] == [direct, role]:
            parts[-1][2] += text
        else:
            parts.append([direct, role, text])
    return "\n".join(names[r] + "：" + s for _, r, s in parts if r in names)


def nomination_text(matter: str, actor: str, anchors: list[dict] | tuple[dict, ...], messages_by_id: dict) -> str:
    """Build actor-attributed search text combining ``matter`` with verified direct utterances."""
    role = {"human": "user", "k": "assistant"}.get(actor)
    if not role:
        return ""
    viewed = source_view(anchors, messages_by_id)
    if not any(is_direct and r == role for is_direct, r, _ in viewed):
        return ""
    direct = "".join(text for is_direct, r, text in viewed if is_direct and r == role)
    return f"{matter} {direct}".strip()
