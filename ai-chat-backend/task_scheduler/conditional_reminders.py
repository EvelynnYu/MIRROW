"""Occurrence-level conditional reviews; no fixed nudges or automatic debt."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta

from . import database as db
from .reminder_decision import decision_notice

logger = logging.getLogger(__name__)


def next_review(decision: dict) -> str:
    minutes = decision.get("review_after_minutes")
    if type(minutes) is int and 1 <= minutes <= 1440:
        return (datetime.now() + timedelta(minutes=minutes)).isoformat()
    return ""


def settle_after_delivery(record: dict, decision: dict) -> None:
    due = next_review(decision)
    if due:
        db.claim_pending_state(record["id"], ["pending", "reviewing", "finalizing"], "review_wait",
                               {"review_due_at": due, "decision_json": ""})
    else:
        db.resolve_pending_reminder(record["id"])


async def save_silent_decision(manager, record: dict, decision: dict, *, phase_started_at: str = "") -> bool:
    """Save the actual public decision before trying to publish its event card."""
    saved = {key: decision.get(key) for key in
             ("decision", "decision_reason", "review_after_minutes")}
    saved["phase_started_at"] = phase_started_at or (
        record.get("triggered_at", "") if not record.get("recheck_stage") else "")
    saved["decided_at"] = datetime.now().isoformat()
    saved['schedule_tool_calls'] = decision.get('schedule_tool_calls') or []
    if not db.claim_pending_state(record["id"], ["pending", "reviewing", "finalizing"],
                                  "decision_ready", {"decision_json": json.dumps(saved, ensure_ascii=False),
                                                     "review_due_at": next_review(saved)}):
        return False
    return await publish_silent_decision(manager, db.get_pending_reminder(record["id"]))


async def publish_silent_decision(manager, record: dict) -> bool:
    if not record or record.get("resolved") or not manager._checkup_notifier:
        return False
    decision = json.loads(record.get("decision_json") or "{}")
    text, metadata = decision_notice(record, decision)
    stage = record.get("recheck_stage", 0)
    result = await manager._checkup_notifier(
        record.get("session_id") or manager._current_session_id or "",
        f"{record['id']}:decision:{stage}", event_type="reminder_decision",
        content=text, metadata=metadata)
    if not isinstance(result, dict) or not (result.get("mutated") or result.get("reason") == "already_persisted"):
        return False
    if decision["decision"] == "defer":
        db.claim_pending_state(record["id"], "decision_ready", "review_wait", {"decision_json": ""})
    else:
        db.resolve_pending_reminder(record["id"], workflow_state="quiet_completed")
    return True


async def review_occurrence(manager, record: dict) -> None:
    rid = record["id"]
    stage = int(record.get("recheck_stage") or 0) + 1
    phase_started_at = datetime.now().isoformat()
    if not db.claim_pending_state(rid, ["pending", "review_wait"], "reviewing", {"recheck_stage": stage}):
        return
    if not manager._recheck_llm_generator:
        db.resolve_pending_reminder(rid, workflow_state="review_failed")
        return
    try:
        material = str(record.get("ai_context") or "")
        material += (f"\n任务创建时间：{record.get('task_created_at') or '未记录'}"
                     f"\n本次事件触发：{record.get('triggered_at') or '未记录'}"
                     f"\n本次复看：{phase_started_at}")
        if record.get("alarm_dismissed_at"):
            material += (f"\n手机已回传按掉时间：{record['alarm_dismissed_at']}"
                         f"\n原回复预留截止：{record.get('grace_due_at') or '未记录'}")
        decision = await manager._recheck_llm_generator(
            record.get("original_message", ""), record.get("task_title", ""),
            record.get("reason", ""), material, stage, record.get("reminder_type", "task"))
        if not isinstance(decision, dict):
            decision = {"message": str(decision or ""), "decision": "notify"}
        current = db.get_pending_reminder(rid)
        if not current or current.get("resolved"):
            return
        from .schedule_actions import execute_reminder_action
        schedule_calls = await execute_reminder_action(decision, session_id=current.get('session_id') or manager._current_session_id or '')
        if decision.get("decision") in {"quiet", "defer"}:
            await save_silent_decision(manager, current, decision, phase_started_at=phase_started_at)
            return
        from visible_reply import clean_visible_reply
        message = clean_visible_reply(str(decision.get("message") or ""))
        if not message or not manager._chat_injector:
            raise ValueError("reminder_review_delivery_unavailable")
        tool_calls = list(schedule_calls)
        if decision.get("band_touch_request") or decision.get("band_touch_parse_error"):
            tool_calls += await manager._execute_band_touch_request(
                decision.get("band_touch_request"), decision.get("band_touch_parse_error", ""))
        delivered = await manager._chat_injector(
            message, is_recheck=True, msg_id=f"{rid}_review_{stage}", is_reminder=True,
            thinking=decision.get("thinking", ""), model_source=decision.get("model_source"), tool_calls=tool_calls)
        if delivered is False:
            raise ValueError("reminder_review_not_persisted")
        settle_after_delivery(current, decision)
    except Exception:
        # A failed/unknown model result is not a decision by AI, nor permission
        # to repeatedly invoke the model on every scheduler tick.
        logger.exception("条件提醒复看未完成: %s", rid)
        current = db.get_pending_reminder(rid)
        if current and current.get("workflow_state") != "decision_ready":
            db.resolve_pending_reminder(rid, workflow_state="review_failed")


async def poll_conditional_reviews(manager) -> None:
    now = datetime.now().isoformat()
    for record in db.get_pending_reminders(resolved=0):
        try:
            if record.get("workflow_state") == "decision_ready":
                await publish_silent_decision(manager, record)
            elif record.get("workflow_state") == "review_wait" and record.get("review_due_at") and record["review_due_at"] <= now:
                await review_occurrence(manager, record)
        except Exception:
            logger.exception("条件提醒事件恢复未完成: %s", record.get("id"))
