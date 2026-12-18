"""Read old conversation rows and new event rows through one context boundary.

``conversation_messages`` remains the only authority.  Legacy receipts and
notifications are projected at read time; a new ``role=event`` row is already
an independent occurrence.  Provider-facing callers receive only supported
chat roles, never the internal event role or raw event payload.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from .notification_projection import build_notification_context_fact, project_notification_message
from .provider_event_humanizer import humanize_provider_events
from .tool_event_projection import merge_tool_receipt_events, project_tool_event


def _calls(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return []
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def event_context_fact(row: Mapping[str, Any], *, wander_level: str = "experience", compact_workshop: bool = False) -> str:
    """Return a bounded fact for a durable event, or empty when not eligible."""
    event_type = str(row.get("event_type") or row.get("eventType") or "")
    if event_type == 'workshop_event':
        from workshop.context import event_fact
        return event_fact(row, compact=compact_workshop)
    if event_type == "tool_event":
        return "\n".join(filter(None, (project_tool_event(call) for call in _calls(row.get("tool_calls") or row.get("toolCalls")))))
    if event_type == "wander_activity":
        from .wander_event_projection import format_wander_activity_event

        return format_wander_activity_event(
            str(row.get("content") or ""), row.get("tool_calls") or row.get("toolCalls"),
            str(row.get("message_id") or row.get("id") or ""), level=wander_level,
            timestamp=str(row.get("timestamp") or ""), live_reading=True)
    if event_type in {"wish_board_update", "social_feed_update", "ambient_listening_observation",
                      "band_action", "checkup_observation"}:
        return ""
    # A new event row is itself an admitted conversation occurrence.  New
    # subtypes with visible text remain in AI's history without another
    # context-builder allow-list edit; only raw/unreadable payloads stay out.
    content = str(row.get("content") or "").strip()
    if content:
        from .text_utils import _redact_tool_fact

        return f"[事件记录] {_redact_tool_fact(content)}"
    return ""


def project_event_for_context(row: Mapping[str, Any], *, wander_level: str = "experience", compact_workshop: bool = False) -> dict[str, Any] | None:
    """Project an internal event into a provider-safe system history item."""
    if row.get('event_type') == 'model_switch':
        from model_provenance import annotate_history
        return annotate_history(dict(row))
    fact = event_context_fact(row, wander_level=wander_level, compact_workshop=compact_workshop)
    if not fact:
        return None
    projected = dict(row)
    projected.update(role="system", content=fact, tool_calls=None, tool_summary=None,
                     notification_projection=True)
    return projected


def _workshop_card_info(row: Mapping[str, Any]) -> tuple[str, str, str]:
    for call in _calls(row.get("tool_calls") or row.get("toolCalls")):
        extra = call.get("extra_data") if isinstance(call, Mapping) else None
        card = extra.get("workshop") if isinstance(extra, Mapping) else None
        if isinstance(card, Mapping):
            title = "AI 的保密工单" if card.get("visibility") == "private" else str(card.get("title") or "")
            return str(card.get("job_id") or ""), str(card.get("kind") or ""), title
    return "", "", ""


def _seconds_between(ts_a: Any, ts_b: Any) -> float | None:
    from datetime import datetime
    raw_a, raw_b = str(ts_a or "").strip(), str(ts_b or "").strip()
    if not raw_a or not raw_b:
        return None
    try:
        dt_a = datetime.fromisoformat(raw_a.replace("Z", "+00:00"))
        dt_b = datetime.fromisoformat(raw_b.replace("Z", "+00:00"))
        if dt_a.tzinfo is None and dt_b.tzinfo is not None:
            dt_a = dt_a.replace(tzinfo=dt_b.tzinfo)
        elif dt_b.tzinfo is None and dt_a.tzinfo is not None:
            dt_b = dt_b.replace(tzinfo=dt_a.tzinfo)
        return abs((dt_b - dt_a).total_seconds())
    except (TypeError, ValueError):
        return None


def _is_chat_turn(item: Mapping[str, Any]) -> bool:
    return (
        item.get("role") == "user"
        or (item.get("role") == "assistant" and item.get("name") != "mirrow_inner_record")
    )


def _merge_provider_events(projected: list[dict[str, Any]], originals: Mapping[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse same-activity duplicate cards and consecutive workshop milestones for chat providers."""
    if len(projected) < 2:
        return projected

    kind_labels = {
        "visit_started": "来访", "visit_finished": "结束", "visit_failed": "中断",
        "visit_interrupted": "中断", "plan": "方案", "confirmed": "确认",
        "failed": "失败", "artifact_shared": "成品", "budget_paused": "暂停",
    }
    domain_hints = {}

    # 1. Collapse consecutive/same-job workshop_event sequences when no user/assistant turn sits in between.
    stage1: list[dict[str, Any]] = []
    idx = 0
    while idx < len(projected):
        cur = projected[idx]
        if cur.get("event_type") != "workshop_event":
            stage1.append(cur)
            idx += 1
            continue
        cur_mid = str(cur.get("message_id") or "")
        cur_job, cur_kind, cur_title = _workshop_card_info(originals.get(cur_mid, cur))
        group = [cur]
        kinds = [kind_labels.get(cur_kind, cur_kind or "更新")]
        j = idx + 1
        while j < len(projected):
            nxt = projected[j]
            if _is_chat_turn(nxt):
                break
            if nxt.get("event_type") != "workshop_event":
                break
            nxt_mid = str(nxt.get("message_id") or "")
            nxt_job, nxt_kind, _ = _workshop_card_info(originals.get(nxt_mid, nxt))
            dt = _seconds_between(group[-1].get("timestamp"), nxt.get("timestamp"))
            same_job = bool(cur_job and nxt_job == cur_job)
            close_in_time = dt is not None and dt <= 1800
            if same_job or close_in_time:
                group.append(nxt)
                label = kind_labels.get(nxt_kind, nxt_kind or "更新")
                if not kinds or kinds[-1] != label:
                    kinds.append(label)
                j += 1
            else:
                break
        if len(group) == 1:
            stage1.append(cur)
        else:
            last = dict(group[-1])
            summary_tail = str(last.get("content") or "").replace("[工作坊记录] ", "", 1)
            prefix = f"[工作坊记录] 「{cur_title or '工作坊工单'}」（{'→'.join(kinds)}）："
            last["content"] = prefix + summary_tail
            stage1.append(last)
        idx = j

    # 2. Deduplicate adjacent twin cards (workshop/social_feed + wander_activity; wander_activity + shared assistant reply).
    drop_indices: set[int] = set()
    for i, item in enumerate(stage1):
        if i in drop_indices:
            continue
        etype = item.get("event_type") or ""
        if etype == "social_feed_update":
            for k in range(max(0, i - 2), min(len(stage1), i + 3)):
                if k == i:
                    continue
                other = stage1[k]
                if other.get("event_type") == "wander_activity":
                    dt = _seconds_between(item.get("timestamp"), other.get("timestamp"))
                    text = str(other.get("content") or "")
                    if (dt is None or dt <= 180) and ("共友圈" in text or "动态" in text):
                        drop_indices.add(i)
                        break
        elif etype in {"workshop_event"}:
            hints = domain_hints.get(etype, ("工作坊", "工单"))
            for k in range(i + 1, min(len(stage1), i + 4)):
                other = stage1[k]
                if _is_chat_turn(other):
                    break
                if other.get("event_type") == "wander_activity":
                    dt = _seconds_between(item.get("timestamp"), other.get("timestamp"))
                    other_text = str(other.get("content") or "")
                    if (dt is not None and dt <= 300) and any(h in other_text for h in hints):
                        cur_text = str(item.get("content") or "")
                        if etype == "workshop_event":
                            # Keep unique artifact note if any, otherwise drop redundant status card.
                            if "成品：" in cur_text and "成品：" not in other_text:
                                other["content"] = other_text + "\n" + cur_text
                            drop_indices.add(i)
                        else:
                            # Merge the domain card header/fact with wander reflection without keeping two separate messages.
                            if len(cur_text) > len(other_text):
                                stage1[i] = {**item, "content": cur_text}
                                drop_indices.add(k)
                            else:
                                drop_indices.add(i)
                        break
        elif etype == "wander_activity":
            mid = str(item.get("message_id") or "")
            aid = mid.removeprefix("activity_event_") if mid.startswith("activity_event_") else ""
            for k in range(i + 1, min(len(stage1), i + 3)):
                other = stage1[k]
                if other.get("role") == "user":
                    break
                if other.get("role") == "assistant" and other.get("name") != "mirrow_inner_record":
                    other_mid = str(other.get("message_id") or "")
                    same_aid = bool(aid and aid in other_mid)
                    is_share = bool(other.get("is_wander") or other.get("event_type") == "play_game")
                    dt = _seconds_between(item.get("timestamp"), other.get("timestamp"))
                    if same_aid or (is_share and dt is not None and dt <= 180):
                        lines = [ln.strip() for ln in str(item.get("content") or "").splitlines() if ln.strip()]
                        if lines:
                            first_line = lines[0]
                            item["content"] = f"{first_line}（详情与感想已随下方分享发出）"
                        break

    return [item for i, item in enumerate(stage1) if i not in drop_indices]


def adapt_history_for_context(rows: list[dict[str, Any]], *, wander_level: str = "experience",
                              for_provider: bool = False, compact_linked_shopping: bool = True) -> list[dict[str, Any]]:
    """One read adapter for old and new rows; never mutate the stored rows."""
    normalized: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item.setdefault("message_id", item.get("id"))
        item.setdefault("event_type", item.get("eventType"))
        item.setdefault("tool_calls", item.get("toolCalls"))
        if for_provider and item.get("role") == "assistant" and item.get("tool_calls"):
            # A compound tool can have both a chronological action and a card
            # delivered with the final reply. Keep the latter on its owner.
            from .shared_card_history import shared_card_history
            item['_shared_card_history'] = shared_card_history(_calls(item['tool_calls']))
        normalized.append(item)
    projected: list[dict[str, Any]] = []
    # New standalone event identities suppress a stale, message-attached copy
    # during a staged rollout or an imported mixed-format history.
    explicit_ids = {
        str(row.get("message_id") or "")
        for row in normalized if row.get("role") == "event"
    }
    merged = merge_tool_receipt_events(normalized)
    for row in merged:
        role = str(row.get("role") or "")
        if False:
            pass
        if role == "event":
            item = project_event_for_context(row, wander_level=wander_level, compact_workshop=for_provider)
        elif role == "notification":
            item = project_notification_message(row)
        elif role == 'user' and row.get('event_type') == 'ui_action:visit_workshop':
            from workshop.ui_action import invitation_fact
            item = {**row, 'role': 'system', 'content': '[界面快捷邀请] ' + invitation_fact(
                row.get('content', ''), row.get('timestamp', ''))}
        elif role == "divider":
            item = None
        elif role == "system" and str(row.get("message_id") or "") in explicit_ids:
            item = None
        elif role in {"user", "assistant", "system"}:
            item = dict(row)
        else:
            item = None
        if item:
            projected.append(item)
    if for_provider:
        from pathlib import Path
        from .provider_presentation import fact_message
        originals = {str(row.get('message_id') or ''): row for row in merged if row.get('message_id')}
        selected = [originals[mid] for item in projected
                    if (mid := str(item.get('message_id') or '')) in originals]
        texts = {str(item.get('message_id') or ''): str(item.get('content') or '') for item in projected}
        overrides = {}
        if compact_linked_shopping and wander_level == 'detail':
            from .workshop_material_projection import projection_overrides as workshop_overrides
            overrides.update(workshop_overrides(selected,
                db_path=Path(__file__).resolve().parents[1] / 'events' / 'wander_runtime.db', provided_texts=texts))
        for item in projected:
            mid = str(item.get('message_id') or '')
            from .wander_narration import identity
            item['_wander_identity'] = identity(originals.get(mid, item))
            if item.get('event_type') == 'wander_activity' and wander_level in {'daily', 'experience'}:
                from .wander_event_projection import inner_event_text, retention_tier
                orig = originals.get(mid, item)
                item['_wander_tier'] = retention_tier(orig.get('tool_calls'))
                item['content'] = inner_event_text(orig, frozen_only=wander_level == 'experience',
                    include_completed_review=wander_level == 'daily')
            elif mid in overrides:
                item['content'] = overrides[mid]
            elif item.get('event_type') == 'band_action':
                from .compact_tool_receipt import band_fact
                from .tool_event_projection import _safe_text
                source = originals.get(mid, item)
                facts = [band_fact(call, _safe_text) for call in _calls(source.get('tool_calls'))
                         if call.get('tool') == 'band_touch']
                if facts:
                    item['content'] = '[手环行为记录] ' + '\n'.join(facts)
            if item.get('notification_projection') or item.get('event_type') == 'tool_event':
                view = fact_message(item, str(item.get('content') or ''))
                item.update(view)
                item['_provider_internal'] = view.get('name') == 'mirrow_inner_record'
        humanize_provider_events(projected, originals)
        from context_builder.context_settings import get_chat_event_config
        if get_chat_event_config()[0]:
            projected = _merge_provider_events(projected, originals)
    return projected


__all__ = ["adapt_history_for_context", "event_context_fact", "project_event_for_context"]
