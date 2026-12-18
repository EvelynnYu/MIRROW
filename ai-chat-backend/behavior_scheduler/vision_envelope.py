"""Shared output contract for every conversational multimodal entry.

The provider returns one JSON object.  The UI receives ``natural_language``;
objective per-image observations stay available for tool receipts and image
message storage without a second vision request.
"""

from __future__ import annotations

import json
from typing import Any, Iterable, Mapping


VISION_RESPONSE_FORMAT = {"type": "json_object"}


def _decode_json_object(content: Any) -> dict[str, Any] | None:
    """Decode the visual envelope without requiring the JSON to fill the body.

    Some providers obey a higher-level receipt/sidecar instruction by adding a
    short line before or after the JSON object.  The image analysis is still
    usable in that case, so scan for the first envelope-shaped object instead
    of discarding the whole response.
    """
    if isinstance(content, Mapping):
        return dict(content)

    text = str(content or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        lines = lines[1:] if lines else lines
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    if not text:
        return None

    try:
        payload = json.loads(text)
        return dict(payload) if isinstance(payload, Mapping) else None
    except (TypeError, ValueError, json.JSONDecodeError):
        pass

    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            candidate, _ = decoder.raw_decode(text[index:])
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        if not isinstance(candidate, Mapping):
            continue
        if any(key in candidate for key in ("natural_language", "sources", "fused_summary")):
            return dict(candidate)
    return None


def vision_image_parts(image_url: str, source_key: str, label: str, *, batch_size: int = 1) -> list[dict[str, Any]]:
    """The same source binding for every conversational visual entry."""
    from vision_image_transport import prepare_image_data_url
    # These keys are assigned by the upload and historical attachment readers.
    compact_png = batch_size > 1 and source_key.startswith(("user_image_", "recalled_image_", "retained_image_"))
    return [
        {"type": "text", "text": f"{label}｜唯一键：{source_key}"},
        {"type": "image_url", "image_url": {"url": prepare_image_data_url(image_url, compact_png=compact_png)}},
    ]


def reserve_vision_source_key(image: dict[str, Any], used_keys: Iterable[str], default: str = "visual_image") -> str:
    """Distinct captures of the same physical source retain distinct identities."""
    used = set(used_keys)
    original = str(image.get("source_key") or default)
    key, count = original, 2
    while key in used:
        key = f"{original}__{count}"
        count += 1
    if key != original:
        image["physical_source_key"] = image.get("physical_source_key") or original
    image["source_key"] = key
    return key


def build_vision_contract(sources: Iterable[Mapping[str, Any]], *, allow_tools: bool = True) -> str:
    labels = {str(s["key"]): str(s.get("label") or s["key"]) for s in sources if s.get("key")}
    example = next(iter(labels), "")
    sample = {"natural_language":"自行决定怎样跟人类伙伴聊","sources":{}, "fused_summary":"综合可见事实","tool_calls":[]}
    if example:
        sample["sources"][example] = {"label":labels[example], "summary":"观察", "visible_evidence":"可见依据",
                                      "confidence":"high/medium/low"}
    actions = ('想接着行动时，在 tool_calls 数组中依次写字符串，每项一个「@工具名 完整自然语言动作@」。'
               if allow_tools else '本轮 tool_calls 必须为 []。')
    return ("【看图后的回复】只输出一个合法 JSON 对象。逐图按来源键填写 sources，看不清的细节标为待核对。"
            "可选情绪 sidecar 位于 natural_language 末尾。" + actions + "\n来源键：" + "、".join(labels) +
            "\n" + json.dumps(sample, ensure_ascii=False, separators=(",", ":")))



def parse_vision_envelope(content: Any, expected_keys: Iterable[str] = ()) -> dict[str, Any] | None:
    """Validate and retain every usable part of a provider JSON response.

    The expected source list is authoritative.  Unknown model-created sources
    are dropped, while omitted or malformed expected sources become a partial
    receipt instead of invalidating the natural reply and the other images.
    """
    payload = _decode_json_object(content)
    if payload is None:
        return None
    # A malformed object/list is not prose and must not leak as a chat bubble.
    natural = payload.get("natural_language")
    natural = natural.strip() if isinstance(natural, str) else ""
    fused = payload.get("fused_summary")
    fused = fused.strip() if isinstance(fused, str) else ""
    raw_sources = payload.get("sources")
    if not isinstance(raw_sources, Mapping):
        raw_sources = {}

    expected = list(dict.fromkeys(str(key).strip() for key in expected_keys if str(key).strip()))
    allowed = set(expected)
    source_keys = expected or [str(key) for key in raw_sources]
    missing_sources: list[str] = []
    unexpected_sources = [str(key) for key in raw_sources if allowed and str(key) not in allowed]

    sources: dict[str, dict[str, Any]] = {}
    for key in source_keys:
        raw = raw_sources.get(key)
        if not isinstance(raw, Mapping):
            missing_sources.append(key)
            continue
        item = dict(raw)
        item["label"] = str(item.get("label") or key).strip()
        for field in ("summary", "visible_evidence"):
            item[field] = item[field].strip() if isinstance(item.get(field), str) else ""
        confidence = item.get("confidence", "unknown")
        item["confidence"] = confidence if isinstance(confidence, (int, float)) else str(confidence or "unknown")
        sources[str(key)] = item

    derived = "；".join(item["summary"] for item in sources.values() if item["summary"])
    fused = fused or derived
    # Visible prose and objective visual evidence are separate channels. A
    # fused summary must never escape as AI's reply when prose is omitted.
    calls = payload.get("tool_calls")
    if not isinstance(calls, list):
        calls = []
    # New responses carry action blocks. A legacy object-only response is
    # still readable during rollout. Never execute both encodings of a batch.
    action_blocks = [item for item in calls if isinstance(item, str)]
    tool_calls = []
    for call in calls:
        if action_blocks or not isinstance(call, Mapping) or not str(call.get("tool") or "").strip():
            continue
        params = call.get("parameters")
        if isinstance(params, Mapping):
            tool_calls.append({"tool": str(call["tool"]).strip(), "parameters": dict(params)})

    if not natural and not tool_calls and not action_blocks:
        return None

    return {
        "natural_language": natural,
        "sources": sources,
        "fused_summary": fused,
        "tool_calls": tool_calls,
        "action_blocks": action_blocks,
        "missing_sources": missing_sources,
        "unexpected_sources": unexpected_sources,
    }


def vision_response_diagnostics(
    content: Any, expected_keys: Iterable[str] = (), *, finish_reason: Any = None,
) -> dict[str, Any]:
    """Shape-only diagnostics: never retain prose, source IDs, URLs or reasoning."""
    expected = list(expected_keys)
    payload = _decode_json_object(content)
    envelope = parse_vision_envelope(content, expected)
    if envelope is not None:
        category = "partial_sources" if envelope["missing_sources"] else "valid"
    elif not content or (isinstance(content, str) and not content.strip()):
        category = "empty_response"
    elif payload is None:
        category = "invalid_json_object"
    elif "natural_language" in payload and not isinstance(payload["natural_language"], (str, type(None))):
        category = "invalid_natural_language_type"
    else:
        category = "missing_reply_or_action"
    known_fields = ("natural_language", "sources", "fused_summary", "tool_calls")
    return {
        "category": category,
        "content_chars": len(content) if isinstance(content, str) else 0,
        "fields_present": [key for key in known_fields if payload is not None and key in payload],
        "expected_sources": len(set(expected)),
        "returned_sources": len(payload["sources"]) if payload and isinstance(payload.get("sources"), Mapping) else 0,
        "missing_sources": len(envelope["missing_sources"]) if envelope else None,
        "finish_reason": finish_reason if isinstance(finish_reason, str) and finish_reason in {
            "stop", "length", "content_filter", "refusal", "tool_calls", "function_call",
        } else "unknown",
    }


def visual_receipt_message(envelope):
    facts = {key: envelope[key] for key in ("sources", "fused_summary", "missing_sources") if key in envelope}
    return {"role": "system", "_material_kind": "tool_receipt",
            "content": "【本轮原图的已分析视觉事实】\n" + json.dumps(facts, ensure_ascii=False)}


def storage_description(envelope: Mapping[str, Any] | None, prefix: str = "user_image_") -> str:
    """Compact objective descriptions for the persisted user image marker."""
    if not isinstance(envelope, Mapping):
        return ""
    sources = envelope.get("sources")
    if not isinstance(sources, Mapping):
        return ""
    parts: list[tuple[str, str]] = []
    for key, item in sources.items():
        if not str(key).startswith(prefix) or not isinstance(item, Mapping):
            continue
        summary = str(item.get("summary") or "").strip()
        evidence = str(item.get("visible_evidence") or "").strip()
        detail = summary or evidence
        if detail:
            label = str(item.get("label") or "").strip()
            parts.append((label, detail))
    if len(parts) == 1:
        return parts[0][1]
    return "；".join(
        f"{label or f'图片{index}'}：{detail}"
        for index, (label, detail) in enumerate(parts, start=1)
    )


__all__ = [
    "VISION_RESPONSE_FORMAT",
    "build_vision_contract",
    "vision_image_parts",
    "reserve_vision_source_key",
    "parse_vision_envelope",
    "visual_receipt_message",
    "vision_response_diagnostics",
    "storage_description",
]
