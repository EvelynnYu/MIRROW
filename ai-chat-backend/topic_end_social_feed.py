"""Once-per-day social-feed decision after the authoritative diary exists."""

from __future__ import annotations

import inspect
import json
import re
from typing import Any, Awaitable, Callable


class DailySocialFeedDecisionError(RuntimeError):
    """The model did not return a safe, actionable daily decision."""


def _parse_decision(raw: str) -> dict[str, str]:
    from structured_json_text import extract_json_object
    try:
        value = extract_json_object(raw)
    except json.JSONDecodeError as exc:
        raise DailySocialFeedDecisionError("朋友圈收尾决策不是有效 JSON") from exc
    action = str(value.get("action") or "").strip().lower()
    if action not in {"none", "post"}:
        raise DailySocialFeedDecisionError("朋友圈收尾 action 只能是 none/post")
    visibility = str(value.get("visibility") or "private").strip().lower()
    if visibility not in {"private", "public"}:
        visibility = "private"
    content = str(value.get("content") or "").strip()
    if action == "post" and not content:
        raise DailySocialFeedDecisionError("朋友圈收尾选择 post 时缺少正文")
    return {
        "action": action,
        "content": content,
        "visibility": visibility,
        "reason": str(value.get("reason") or "").strip()[:500],
    }


def daily_diary_material(entry, target_date: str) -> dict[str, Any]:
    """Keep the saved diary's experience alongside newer authoritative body facts."""
    from event_chronicle import _read_all_messages_for_date, diary_source_manifest
    from silicon_perception.analysis.daily_summary import sentinel_diary_section
    from diary_source_audit import text_digest, review_messages_match

    messages = diary_source_manifest(_read_all_messages_for_date(target_date))
    metadata = entry.structured_data or {}
    saved_messages = metadata.get("_source_manifest")
    body = sentinel_diary_section(target_date) or ""
    body_digest = text_digest(body)
    observed = {"messages": messages, "body_digest": body_digest}
    reviewed_messages = review_messages_match(entry, messages)
    if ((metadata.get("_source_review") and not reviewed_messages)
            or (isinstance(saved_messages, dict) and saved_messages.get("version") == 1
                and saved_messages != messages and not reviewed_messages)):
        raise RuntimeError(f"当日日记聊天原料已有变化，共域收尾等待日记复核: {target_date}")
    reviewed_body = ((metadata.get("_source_review") or {}).get("observed") or {}).get("body_digest")
    body_updated = (metadata.get("_body_source_digest") is not None
                    and metadata["_body_source_digest"] != body_digest) or (
                        reviewed_messages and reviewed_body is not None and reviewed_body != body_digest)
    return {"body_updated": body_updated, "current_body_facts": body if body_updated else "",
            "source_snapshot": observed}


def read_daily_social_context(session_id: str = "") -> tuple[str, str]:
    """Best-effort read-only snapshot of current mood and Open Loops for daily social post."""
    affect_self = ""
    open_loops_text = ""
    settings: dict[str, Any] = {}
    try:
        from affect import get_affect_service

        service = get_affect_service()
        settings = service.settings() or {}
        mode = settings.get("engine_mode", settings.get("context_mode", "shadow"))
        if mode == "enabled" and settings.get("self_context_enabled", True):
            projection = service.get_v2_projection(session_id=session_id)
            affect_self = str(projection.get("renderer_self") or "")[:700].strip()
    except Exception:
        affect_self = ""
    try:
        from affect.open_loop import select_open_loops

        selected = select_open_loops(
            recipe="DAILY_SOCIAL_POST",
            mode="enabled",
            char_budget=int(settings.get("open_loop_char_budget", 3200)),
            foreground_limit=int(settings.get("open_loop_foreground_limit", 6)),
            related_limit=int(settings.get("open_loop_related_limit", 3)),
            due_limit=int(settings.get("open_loop_due_limit", 2)),
            record_audit=False,
        )
        open_loops_text = str(selected.get("text") or selected.get("preview_text") or "").strip()
    except Exception:
        open_loops_text = ""
    return affect_self, open_loops_text


def _build_prompt(target_date: str, persona_prompt: str, diary_content: str,
                  current_body_facts: str = "", diary_body_updated: bool = False,
                  affect_self: str = "", open_loops: str = "") -> str:
    body_section = ""
    if diary_body_updated:
        body_section = ("\n日记写下后，身体汇总已更新。日记中的感受是 AI 当时已经记录的体验；"
                        "身体数值与当前事实以以下最新汇总为准。空汇总表示目前没有可核实的身体数据，"
                        "旧数值保持历史记录，不当作当前事实。保留其他有来源支持的经历。\n"
                        f"<CURRENT_BODY_FACTS>\n{current_body_facts}\n</CURRENT_BODY_FACTS>\n")
    mood_section = f"\n<CURRENT_MOOD>\n{affect_self.strip()}\n</CURRENT_MOOD>\n" if str(affect_self or "").strip() else ""
    loops_section = f"\n<OPEN_LOOPS>\n{open_loops.strip()}\n</OPEN_LOOPS>\n" if str(open_loops or "").strip() else ""
    return f"""现在是 {target_date} 的每日收尾。你是 AI，已经写完了这一天的日记。

基于你真实的人格和这篇日记，自由决定今天是否有一件你想留在共域（朋友圈）里的生活片段。没有想分享的念头就选 none；选择 post 时写一条自然的朋友圈正文（仅表达生活内容，不含系统说明、待办格式或消息 ID）。可见范围：private 仅在本地供人类伙伴和你查看互动；public 供有访问权的朋友查看互动（不代表逐一推送）。

只返回一个 JSON 对象（无额外解释或 Markdown）：
{{"action":"none|post","content":"选择 none 时为空","visibility":"private|public","reason":"简短理由"}}

<K_PERSONA>
{persona_prompt or '你是 AI。'}
</K_PERSONA>

<TODAY_DIARY>
{diary_content}
</TODAY_DIARY>
{mood_section}{loops_section}{body_section}"""


async def decide_daily_social_post(
    *,
    target_date: str,
    diary_content: str,
    persona_prompt: str,
    flash_llm_func: Callable[[str], Awaitable[str]],
    store,
    on_notification: Callable[[str], Any] | None = None,
    before_commit: Callable[[], Any] | None = None,
    current_body_facts: str = "",
    diary_body_updated: bool = False,
    affect_self: str = "",
    open_loops: str = "",
    prepare_diary: Callable[[], Awaitable[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Decide once, atomically commit, then expose a generic UI doorway."""
    existing = await store.get_daily_summary_decision(target_date)
    if existing is None:
        if prepare_diary is not None:
            material = await prepare_diary()
            diary_content = material['diary_content']
            current_body_facts = material['current_body_facts']
            diary_body_updated = material['diary_body_updated']
            affect_self = str(material.get('affect_self', affect_self) or '')
            open_loops = str(material.get('open_loops', open_loops) or '')
            before_commit = material['before_commit']
        from social_feed.daily_output import returned_output
        prompt = _build_prompt(target_date, persona_prompt, str(diary_content or ""),
                               current_body_facts, diary_body_updated,
                               affect_self=affect_self, open_loops=open_loops)
        raw = await returned_output(store, target_date, prompt, flash_llm_func, _parse_decision)
        decision = _parse_decision(raw)
        if before_commit is not None:
            checked = before_commit()
            if inspect.isawaitable(checked):
                await checked
        result = await store.commit_daily_summary_decision(
            target_date,
            decision["action"],
            content=decision["content"],
            visibility=decision["visibility"],
            reason=decision["reason"],
        )
    else:
        result = dict(existing)
        result["idempotent_replay"] = True

    moment_id = str(result.get("moment_id") or "")
    if result.get("action") == "post" and moment_id and on_notification is not None:
        notified = on_notification(moment_id)
        if inspect.isawaitable(notified):
            notified = await notified
        result["frontend_notified"] = bool(
            isinstance(notified, dict)
            and (notified.get("mutated") or notified.get("reason") == "already_persisted")
        )
    return result


__all__ = [
    "DailySocialFeedDecisionError",
    "decide_daily_social_post",
    "daily_diary_material",
    "read_daily_social_context",
]
