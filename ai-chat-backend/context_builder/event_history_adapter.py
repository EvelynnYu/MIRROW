"""Read old conversation rows and new event rows through one context boundary.

``conversation_messages`` remains the only authority.  Legacy receipts and
notifications are projected at read time; a new ``role=event`` row is already
an independent occurrence.  Provider-facing callers receive only supported
chat roles, never the internal event role or raw event payload.
"""

from __future__ import annotations

import json
import re
from typing import Any, Mapping

from .notification_projection import build_notification_context_fact, project_notification_message
from .provider_event_humanizer import _compact_ui_workshop_invite, compact_workshop_event_text, humanize_provider_events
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
    known = build_notification_context_fact(row)
    if known:
        return known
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


_WORKSHOP_MILESTONE_PRIORITY: dict[str, int] = {
    "published": 80, "accepted_work": 70, "artifact_shared": 65, "ready": 60,
    "failed": 50, "recovery_required": 50, "quality_blocked": 50, "budget_paused": 50,
    "decision_required": 50, "visit_failed": 50, "visit_interrupted": 50,
    "decision_answered": 40, "modified": 40, "inspiration_added": 40,
    "confirmed": 40, "plan": 40, "accepted": 40,
    "cabinet_visited": 30, "resource_approval": 30, "visit_finished": 20, "visit_started": 10,
}


def _is_workshop_share_assistant(item: Mapping[str, Any]) -> bool:
    return item.get("role") == "assistant" and str(item.get("message_id") or "").startswith("wander_workshop_share_")


_WS_JOB_ID_RE = re.compile(r"\b[0-9a-f]{32}\b")


def _workshop_activity_job_id(text: str) -> str:
    raw = str(text or "")
    if "工作坊" not in raw:
        return ""
    match = _WS_JOB_ID_RE.search(raw)
    return match.group(0) if match else ""


def _compact_earlier_workshop_retry(text: str) -> str:
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    if not lines:
        return text
    header_end = next(
        (idx for idx, ln in enumerate(lines)
         if "你当时的漫想：" in ln or "AI 的漫想事件：" in ln or "工作坊·" in ln),
        0,
    )
    kept = list(lines[:header_end + 1])
    kept[-1] = kept[-1] + "（同工单较早尝试，最新进展见下方）"
    return "\n".join(kept)


def _is_redundant_visit_finish_after_share(content: str) -> bool:
    """True when a post-milestone visit_finished carries no new catalog/error beyond the share."""
    lines = [ln.strip() for ln in str(content or "").splitlines() if ln.strip()]
    if not lines or lines[0] != "[工作坊记录] 工作坊来访结束":
        return False
    tail = " ".join(lines[1:])
    if not tail:
        return True
    if any(token in tail for token in ("看过作品目录：", "未完成：", "失败", "暂停", "中断", "错误", "revision_required")):
        return False
    return all(
        seg.strip() == "" or seg.strip().startswith(("当时工作坊还有", "AI提交的原话：", "AI本次真实成品处置："))
        for seg in re.split(r"(?=当时工作坊还有|AI提交的原话：|AI本次真实成品处置：)", tail)
    )


def _select_workshop_group_content(
    group: list[dict[str, Any]], originals: Mapping[str, dict[str, Any]],
) -> tuple[dict[str, Any], str]:
    """Select the richest milestone in a workshop group and merge any unique secondary facts."""
    best_idx = 0
    best_score = (-1, -1)
    best_title = ""
    for idx, item in enumerate(group):
        mid = str(item.get("message_id") or "")
        _, kind, title = _workshop_card_info(originals.get(mid, item))
        score = (_WORKSHOP_MILESTONE_PRIORITY.get(kind, 25), idx)
        if score > best_score:
            best_score = score
            best_idx = idx
            best_title = title
    best = group[best_idx]
    content = compact_workshop_event_text(str(best.get("content") or ""))
    lines = content.splitlines()
    head = lines[0] if lines else ""
    tail_lines = list(lines[1:])
    if "成品：" not in content:
        for item in group:
            item_text = compact_workshop_event_text(str(item.get("content") or ""))
            m_art = re.search(r"成品：[^）\n]+", item_text)
            if m_art and head:
                head = f"{head}（{m_art.group(0)}）"
                break
    if best_title in ("AI 的保密工单", "你的保密工单") and "：" not in head.split("·", 1)[-1]:
        for item in group:
            mid = str(item.get("message_id") or "")
            _, kind, _ = _workshop_card_info(originals.get(mid, item))
            if kind in ("visit_finished", "visit_failed", "visit_interrupted"):
                item_head = compact_workshop_event_text(str(item.get("content") or "")).splitlines()[0]
                if "：" in item_head:
                    pause_detail = item_head.split("：", 1)[1].strip()
                    pause_detail = re.sub(r"^这次工作坊", "", pause_detail).rstrip("。")
                    if pause_detail and pause_detail not in ("合作已完成", "来访已结束"):
                        head = f"{head}（{pause_detail}）"
                        break
    for idx, item in enumerate(group):
        if idx == best_idx:
            continue
        mid = str(item.get("message_id") or "")
        _, kind, _ = _workshop_card_info(originals.get(mid, item))
        if kind == "visit_finished":
            item_text = compact_workshop_event_text(str(item.get("content") or ""))
            for ln in item_text.splitlines()[1:]:
                stripped = ln.strip()
                if stripped.startswith(("当时工作坊还有", "看过作品目录：")) and stripped not in tail_lines:
                    tail_lines.append(stripped)
    merged_text = "\n".join(part for part in (head, *tail_lines) if part) or content
    return best, merged_text


def _collapse_workshop_events(
    items: list[dict[str, Any]], originals: Mapping[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Collapse consecutive or same-job workshop_event runs into one milestone line."""
    if len(items) < 2:
        return items
    collapsed: list[dict[str, Any]] = []
    idx = 0
    while idx < len(items):
        cur = items[idx]
        if cur.get("event_type") != "workshop_event":
            collapsed.append(cur)
            idx += 1
            continue
        cur_mid = str(cur.get("message_id") or "")
        cur_job, _, _ = _workshop_card_info(originals.get(cur_mid, cur))
        group = [cur]
        j = idx + 1
        while j < len(items):
            nxt = items[j]
            if _is_chat_turn(nxt) or nxt.get("event_type") != "workshop_event":
                break
            nxt_mid = str(nxt.get("message_id") or "")
            nxt_job, _, _ = _workshop_card_info(originals.get(nxt_mid, nxt))
            dt = _seconds_between(group[-1].get("timestamp"), nxt.get("timestamp"))
            same_job = bool(cur_job and nxt_job == cur_job)
            close_in_time = dt is not None and dt <= 1800
            if same_job or close_in_time:
                group.append(nxt)
                j += 1
            else:
                break
        if len(group) == 1:
            collapsed.append(cur)
        else:
            best, content = _select_workshop_group_content(group, originals)
            merged_item = dict(best)
            if group[-1].get("timestamp"):
                merged_item["timestamp"] = group[-1]["timestamp"]
            merged_item["content"] = content
            collapsed.append(merged_item)
        idx = j
    return collapsed


def _merge_provider_events(projected: list[dict[str, Any]], originals: Mapping[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse same-activity duplicate cards and consecutive workshop milestones for chat providers."""
    if len(projected) < 2:
        return projected

    domain_hints: dict[str, tuple[str, ...]] = {}
    stage1 = _collapse_workshop_events(projected, originals)

    drop_indices: set[int] = set()
    for i, item in enumerate(stage1):
        if item.get("event_type") != "wander_activity":
            continue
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
                    text = str(item.get("content") or "")
                    has_nearby_workshop = False
                    if "工作坊" in text:
                        for m in range(max(0, i - 3), min(len(stage1), i + 3)):
                            if m == i:
                                continue
                            rel = stage1[m]
                            if rel.get("event_type") == "workshop_event" or _is_workshop_share_assistant(rel):
                                rel_dt = _seconds_between(rel.get("timestamp"), item.get("timestamp"))
                                if rel_dt is None or rel_dt <= 300:
                                    has_nearby_workshop = True
                                    break
                    if has_nearby_workshop:
                        drop_indices.add(i)
                    else:
                        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
                        if lines:
                            item["content"] = f"{lines[0]}（已分享给人类伙伴）"
                    break

    for i, item in enumerate(stage1):
        if i in drop_indices:
            continue
        etype = item.get("event_type") or ""
        if etype == "social_feed_update":
            for k in range(max(0, i - 2), min(len(stage1), i + 3)):
                if k == i or k in drop_indices:
                    continue
                other = stage1[k]
                if other.get("event_type") == "wander_activity":
                    dt = _seconds_between(item.get("timestamp"), other.get("timestamp"))
                    text = str(other.get("content") or "")
                    if (dt is None or dt <= 180) and ("共友圈" in text or "动态" in text):
                        drop_indices.add(i)
                        break
        elif etype in {"workshop_event"}:
            if etype == "workshop_event" and _is_redundant_visit_finish_after_share(str(item.get("content") or "")):
                has_prior = False
                for m in range(max(0, i - 3), i):
                    if m in drop_indices:
                        continue
                    rel = stage1[m]
                    if rel.get("event_type") == "workshop_event" or _is_workshop_share_assistant(rel):
                        rel_dt = _seconds_between(rel.get("timestamp"), item.get("timestamp"))
                        if rel_dt is not None and rel_dt <= 180:
                            has_prior = True
                            break
                if has_prior:
                    drop_indices.add(i)
                    continue
            hints = domain_hints.get(etype, ("工作坊", "工单"))
            for k in range(i + 1, min(len(stage1), i + 4)):
                if k in drop_indices:
                    continue
                other = stage1[k]
                if _is_chat_turn(other) and not (etype == "workshop_event" and _is_workshop_share_assistant(other)):
                    break
                if other.get("event_type") == "wander_activity":
                    dt = _seconds_between(item.get("timestamp"), other.get("timestamp"))
                    other_text = str(other.get("content") or "")
                    if (dt is not None and dt <= 300) and any(h in other_text for h in hints) and ("（已分享给人类伙伴）" not in other_text):
                        cur_text = str(item.get("content") or "")
                        if etype == "workshop_event":
                            if "成品：" in cur_text and "成品：" not in other_text:
                                other["content"] = other_text + "\n" + cur_text
                            drop_indices.add(i)
                        else:
                            if len(cur_text) > len(other_text):
                                stage1[i] = {**item, "content": cur_text}
                                drop_indices.add(k)
                            else:
                                drop_indices.add(i)
                        break

    merged = [item for i, item in enumerate(stage1) if i not in drop_indices]
    idx = 0
    while idx < len(merged):
        cur = merged[idx]
        cur_job = _workshop_activity_job_id(str(cur.get("content") or "")) if cur.get("event_type") == "wander_activity" else ""
        if not cur_job:
            idx += 1
            continue
        j = idx + 1
        while j < len(merged):
            nxt = merged[j]
            if nxt.get("event_type") != "wander_activity":
                break
            if _workshop_activity_job_id(str(nxt.get("content") or "")) != cur_job:
                break
            j += 1
        if j - idx > 1:
            for k in range(idx, j - 1):
                merged[k] = {**merged[k], "content": _compact_earlier_workshop_retry(str(merged[k].get("content") or ""))}
        idx = j
    return merged


def adapt_history_for_context(rows: list[dict[str, Any]], *, wander_level: str = "experience",
                              for_provider: bool = False, compact_linked_shopping: bool = True,
                              compact_workshop: bool | None = None) -> list[dict[str, Any]]:
    """One read adapter for old and new rows; never mutate the stored rows."""
    use_compact_workshop = for_provider if compact_workshop is None else compact_workshop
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
            item = project_event_for_context(row, wander_level=wander_level, compact_workshop=use_compact_workshop)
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
    elif use_compact_workshop:
        originals = {str(row.get('message_id') or ''): row for row in merged if row.get('message_id')}
        for item in projected:
            etype = item.get('event_type')
            if etype == 'workshop_event':
                item['content'] = compact_workshop_event_text(str(item.get('content') or ''))
            elif etype == 'ui_action:visit_workshop':
                item['content'] = _compact_ui_workshop_invite(str(item.get('content') or ''))
        projected = _collapse_workshop_events(projected, originals)
    return projected


__all__ = ["adapt_history_for_context", "event_context_fact", "project_event_for_context"]
