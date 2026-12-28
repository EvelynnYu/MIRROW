"""Objective LLM-facing projection of one persisted tool event.

The original receipt stays in ``conversation_messages.tool_calls``.  This
module deliberately takes a single receipt, so an event-stream reader can
place it at its own occurrence time instead of after the final assistant NL.
"""

from __future__ import annotations

import re
import json
from typing import Any, Mapping

from .text_utils import _NON_CONTEXT_TOOLS, _TOOL_LABELS, _redact_tool_fact, _tool_fact_status


_RETRIEVAL_TOOLS = {"bookshelf", "deep_recall", "web_search", "fetch_source_details"}
_SENSORY_TOOLS = {"eyes", "check_phone", "take_screenshot", "capture_camera", "checkup_now"}
_INDEPENDENT_EVENT_TOOLS = {"ambient_event_link"}
_BINARY_RUN = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{256,}={0,2}(?![A-Za-z0-9+/])")
_QUOTED_SECRET = re.compile(
    r'(?i)(["\'](?:api[_-]?key|access[_-]?token|token|secret|password|authorization|cookie)["\']\s*:\s*["\'])[^"\']+'
)


def _safe_text(value: Any) -> str:
    """Retain textual results while excluding common inline binary payloads."""
    text = _redact_tool_fact(value)
    text = _QUOTED_SECRET.sub(r"\1[已隐藏]", text)
    return _BINARY_RUN.sub("[二进制数据已省略]", text)


def _query_subject(params: Any) -> str:
    if not isinstance(params, Mapping):
        return ""
    # Queries may be nested by the tool compiler.  Preserve only the search
    # subject, never the full parameter object or credentials.
    for key in ("query", "search_query", "keyword", "keywords", "topic", "source_id"):
        value = params.get(key)
        if isinstance(value, (str, int, float)) and str(value).strip():
            return _safe_text(value)
    return ""


def project_tool_event(receipt: Mapping[str, Any] | Any) -> str:
    """Return one source-labelled fact, or empty for separately-owned events."""
    if not isinstance(receipt, Mapping):
        return ""
    name = str(receipt.get("tool") or receipt.get("name") or "").strip()
    if name == 'book_choices':
        return ''  # Keep the candidate replies attached to AI's message.
    if name in ('essay_card', 'reading_illustration', 'craft_html'):
        return ''  # The shared work stays attached to AI's communication.
    if (not name or name in _NON_CONTEXT_TOOLS
            or name in _INDEPENDENT_EVENT_TOOLS):
        return ""
    extra = receipt.get("extra_data") if isinstance(receipt.get("extra_data"), Mapping) else {}
    if name == 'manage_social_feed':
        from social_feed.tool_receipt import visit_fact
        params = receipt.get('parameters') or {}
        status = _tool_fact_status(dict(receipt))
        if status == '未执行' and '参数 action 值' in str(receipt.get('error') or ''):
            return '[工具事件] 共域请求未执行，动作名称无效。'
        fact = visit_fact(extra.get('social_feed'), params if isinstance(params, Mapping) else {},
                          success=status == '成功')
        if fact:
            return '[工具事件] ' + _safe_text(fact).rstrip('。') + '。'
    if name == 'xiaohongshu':
        from xhs_actions.receipt import history_fact
        return _safe_text(history_fact(extra.get('xhs_summary'), receipt.get('result'), receipt.get('error'),
                                       status=_tool_fact_status(dict(receipt))))
    if name == 'browse_xiaohongshu':
        from wander_manager.xhs_browse_context import brief
        return brief(receipt)
    if name == 'xiaohongshu_interactions' and extra.get('xhs_interactions'):
        from xhs_interactions.context import brief
        return brief(extra['xhs_interactions'])
    if name == 'publish_xiaohongshu' and extra.get('xhs_publication'):
        from xhs_publish.service import experience
        return experience(extra['xhs_publication'])
    if name == 'band_touch' and extra.get('band_notice_id'):
        return ''  # The separately persisted notification owns this fact.
    if name == 'band_touch':
        from .compact_tool_receipt import band_fact
        return '[工具事件] ' + band_fact(receipt, _safe_text)
    if (extra.get("music_card") or extra.get("attachment_kind") == "music"
            or extra.get("xhs_comment") or extra.get("xhs_post_card")
            or extra.get("workshop")):
        return ""  # Existing domain cards own these specialized event facts.
    status = _tool_fact_status(dict(receipt))
    from .compact_tool_receipt import compact_fact
    if name == "send_voice":
        return '[语音事件] ' + ('AI发送了一段语音。' if status == '成功' else f'AI生成语音：{status}。')
    label = _TOOL_LABELS.get(name, "执行一项操作")
    if name in _RETRIEVAL_TOOLS:
        subject = _query_subject(receipt.get("parameters"))
        description = _safe_text(receipt.get("description"))
        what = subject or description or "资料"
        # Retrieval material is available in its original receipt but is not
        # replayed on every following turn.  Absence/failure remains explicit.
        retrieval_label = {"bookshelf": "翻阅书柜", "deep_recall": "深度回忆", "web_search": "检索公开资料", "fetch_source_details": "读取资料原文"}[name]
        from .compact_tool_receipt import readable_result
        error = readable_result(receipt.get('error'), _safe_text)
        result = readable_result(receipt.get('result'), _safe_text)
        outcome = '' if status == '成功' else f'；{status}' + (f'：{error}' if error else '')
        if status == '成功' and result.startswith(('未找到', '没有找到', '没搜到')):
            outcome = '；未找到匹配材料'
        return f"[工具事件] AI{retrieval_label}，查找「{what}」{outcome}。"
    error = _safe_text(receipt.get("error"))
    if name == 'eyes' and extra.get('vision_analyzed') is True:
        # The visual reply already produced this short observation alongside
        # NL. Preserve its meaning, not image bytes or the full per-source JSON.
        summary = _safe_text(receipt.get('result'))
        if summary:
            incomplete = []
            if status != '成功':
                incomplete.append(status)
            if error:
                incomplete.append(error)
            missing = extra.get('analysis_missing_sources') or []
            if missing:
                incomplete.append('未完成分析：' + '、'.join(_safe_text(item) for item in missing))
            for item in extra.get('errors') or []:
                text = _safe_text(item)
                if text and text not in incomplete:
                    incomplete.append(text)
            return '[感知事件] AI的视觉观察：' + summary + ('；' + '；'.join(incomplete) if incomplete else '')
    if name in _SENSORY_TOOLS:
        # Camera/screen results often contain a large analysis already told in
        # the adjacent NL; retain the outcome without duplicating the scene.
        from .compact_tool_receipt import LABELS
        label = LABELS.get(name, label)
        outcome = '已取得观察回执' if status == '成功' else status
        return f'[感知事件] AI{label}，{outcome}' + (f'；{error}' if error else '') + '。'
    return '[工具事件] ' + compact_fact(receipt, _safe_text)


def merge_tool_receipt_events(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Derive chronological events from the original message table alone.

    New receipts carry their own ID and completion time inside the existing
    ``tool_calls`` JSON.  Historical receipts without both fields remain on
    the legacy message-attached projection.  No derived data is persisted.
    """
    from time_utils import parse_ts

    merged: list[dict[str, Any]] = []
    seen_ids: set[str] = {str(row.get('message_id') or row.get('id') or '')
                          for row in messages if row.get('role') == 'event'}
    for message in messages:
        current = dict(message)
        # A standalone event owns its receipt.  Never split its payload a
        # second time or clear the very data its projection needs.
        if current.get("role") == "event":
            merged.append(current)
            continue
        raw = current.get("tool_calls")
        if raw:
            try:
                calls = json.loads(raw) if isinstance(raw, str) else raw
            except (TypeError, ValueError):
                calls = None
            if isinstance(calls, list):
                remaining = []
                for call in calls:
                    event_id = str(call.get("event_id") or "") if isinstance(call, dict) else ""
                    occurred_at = str(call.get("completed_at") or "") if isinstance(call, dict) else ""
                    fact = project_tool_event(call)
                    if not (event_id.startswith("tool_event:") and occurred_at and fact):
                        remaining.append(call)
                        continue
                    if event_id not in seen_ids:
                        seen_ids.add(event_id)
                        merged.append({
                            "role": "system",
                            "content": fact,
                            "timestamp": occurred_at,
                            "message_id": event_id,
                            "session_id": current.get("session_id", ""),
                            "active_date": current.get("active_date", ""),
                            "event_type": "tool_event",
                            "tool_calls": None,
                            "tool_summary": None,
                        })
                if len(remaining) != len(calls):
                    current["tool_calls"] = json.dumps(remaining, ensure_ascii=False)
                    if not remaining:
                        current["tool_summary"] = None
        merged.append(current)
    return sorted(merged, key=lambda item: parse_ts(str(item.get("timestamp") or "")))


__all__ = ["project_tool_event", "merge_tool_receipt_events"]
