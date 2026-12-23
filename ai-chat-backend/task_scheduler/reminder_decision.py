"""One AI decision for a reminder occurrence, with a public, durable rationale."""

from __future__ import annotations

import json
import logging
from datetime import datetime

from .task_context import task_context


DECISION_CONTRACT = """提醒到点了，或者到了我上次约好再看一眼的时候。这会儿要跟人类伙伴说一声，安静收尾，还是过会儿再看？结合彼此的关系、任务和新观察决定。她说睡了、屏幕亮着和实际操作是三回事；没回消息的缘由要看当时的情况。任务背景是当时的事；结束这一次，后面的重复日程照常。约了原生响铃，首次选 notify；之后按实际情况选。
只输出 JSON：{"decision":"notify|quiet|defer","reason":"给人类伙伴和未来自己的简短说明","message":"notify 的自然消息，其余为空","review_after_minutes":null,"task_action":""}。defer 填整数 1–1440 分钟，quiet 填 null。notify 只有约好时间才再唤醒；到时看新情况，语气自定，未回复不自动记账。手环只随 notify 消息发送。三种决定都可另填即时或延时查岗、查询或取消排期；每个动作一个闭合块，无动作留空。本次决定独立保存。"""


def parse_decision(raw: str, *, hard_alarm: bool = False) -> dict:
    text = raw.strip()
    if text.startswith("```json") and text.endswith("```"):
        text = text[7:-3].strip()
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("reminder_decision_not_object")
    action = value.get("decision")
    reason = value.get("reason")
    message = value.get("message", "")
    delay = value.get("review_after_minutes")
    if action not in {"notify", "quiet", "defer"} or not isinstance(reason, str) or not reason.strip():
        raise ValueError("reminder_decision_invalid")
    if not isinstance(message, str):
        raise ValueError("reminder_message_invalid")
    if delay is not None and (type(delay) is not int or not 1 <= delay <= 1440):
        raise ValueError("reminder_review_time_invalid")
    if action == "defer" and delay is None:
        raise ValueError("reminder_defer_requires_time")
    if action == "quiet" and delay is not None:
        raise ValueError("reminder_quiet_has_review")
    if hard_alarm and action != "notify":
        raise ValueError("explicit_alarm_requires_delivery")
    from proactive_band_touch import split_output
    from visible_reply import clean_visible_reply
    visible, band, error = split_output(message)
    visible = clean_visible_reply(visible)
    if action == "notify" and not visible:
        raise ValueError("reminder_notify_requires_message")
    if action != "notify" and (message.strip() or band):
        raise ValueError("silent_reminder_has_delivery")
    from .schedule_actions import parse_reminder_action
    try:
        schedule_request = parse_reminder_action(value.get('task_action'))
    except ValueError:
        # The optional action cannot invalidate an independently verified decision.
        logging.getLogger(__name__).warning("提醒附带的 task_action 格式无效，跳过该动作")
        schedule_request = None
    return {"decision": action, "decision_reason": reason.strip(), "message": visible,
            "schedule_request": schedule_request,
            "review_after_minutes": delay, "band_touch_request": band,
            "band_touch_parse_error": error}


async def generate_decision(*, material: str, persona: str, session_id: str,
                            usage_tag: str, hard_alarm: bool = False) -> dict:
    from context_builder import ContextBuilder, commit_context_result
    from context_builder.assembly import assemble_context_result
    from context_builder.channel_projection import backend_turn
    from proactive_band_touch import output_instruction
    from proactive_checkup import output_instruction as checkup_instruction
    from open_loops.sidecar import WANDER_OPEN_LOOP_INSTRUCTION, apply_open_loop_updates
    from llm_client import call_llm_api_flash

    built = await ContextBuilder.build("REMINDER_PUSH", persona=persona, mood="",
                                       task_info=material, context_query=material,
                                       session_id=session_id)
    messages = assemble_context_result(built)
    messages.append(backend_turn(DECISION_CONTRACT + output_instruction() + '\n' + checkup_instruction()
                                + '本入口将查岗与排期动作写入 task_action 字符串。\n' + WANDER_OPEN_LOOP_INSTRUCTION))
    response = await call_llm_api_flash(messages, temperature=0.7, enable_thinking=True,
                                       usage_tag=usage_tag, json_mode=True)
    commit_context_result(built)
    raw_content = str(response.get("content") or "")
    parsed = parse_decision(raw_content, hard_alarm=hard_alarm)
    try:
        dec_text = raw_content.strip()
        if dec_text.startswith("```json") and dec_text.endswith("```"):
            dec_text = dec_text[7:-3].strip()
        raw_obj = json.loads(dec_text)
        if isinstance(raw_obj, dict) and raw_obj.get("open_loop_updates"):
            apply_open_loop_updates(raw_obj.get("open_loop_updates"), source="reminder_push")
    except Exception:
        pass
    parsed.update(thinking=str(response.get("reasoning") or ""), model_source=response.get("model_source"))
    return parsed


def create_reminder_llm_generator(*, persona_provider, session_id_provider):
    async def generate(task):
        return await generate_decision(
            material=task_context(task) + f"\n本次首次触发时间：{datetime.now().isoformat()}",
            persona=persona_provider() or "", session_id=session_id_provider() or "",
            usage_tag="reminder_push", hard_alarm=bool(task.alarm_enabled))
    return generate


def decision_notice(record: dict, decision: dict) -> tuple[str, dict]:
    """Visible copy is a decision record, never a fabricated OS alarm receipt."""
    action = decision["decision"]
    title = str(record.get("task_title") or "提醒")
    from .reminder_presentation import natural_date, natural_time, ordinal, read_schedule, reminder_number, schedule_label
    number = reminder_number(record.get("recheck_stage"))
    snapshot = read_schedule(record)
    kind = "闹钟提醒" if snapshot.get("alarm_enabled") else "提醒"
    phase = "（复看）" if number > 1 else ""
    verb = "按掉了" if action == "quiet" else "暂缓了"
    reason = str(decision.get("decision_reason") or "")
    phase_at = decision.get("phase_started_at") or (record.get("triggered_at") if number == 1 else "")
    when = f"触发时间：{natural_time(phase_at)}" if phase_at else f"处理时间：{natural_time(decision.get('decided_at'))}"
    schedule = schedule_label(snapshot)
    setting = f"设置于{natural_date(record.get('task_created_at'))}" if record.get("task_created_at") else ""
    setting = "，".join(part for part in (setting, schedule) if part)
    text = f"⏰ AI {verb}{ordinal(number)}{kind}{phase}「{title}」\n{when}"
    if setting:
        text += f"（{setting}）"
    text += f"\n当时的想法：{reason}"
    if action == "defer":
        text += f"\n约 {decision['review_after_minutes']} 分钟后再看。"
    calls = decision.get('schedule_tool_calls') or []
    for call in calls:
        if call.get('tool') == 'checkup_now':
            from context_builder.tool_event_projection import project_tool_event
            text += '\n' + project_tool_event(call).removeprefix('[工具事件] ')
        else:
            text += '\n排期操作结果：' + str(call.get('result') or call.get('error') or '未返回执行结果')
    item = {"tool": "reminder_decision", "status": "success", "description": "AI 的提醒决定",
            "result": text, "extra_data": {"reminder_decision": {
                "schema_version": 2, "decision": action, "reason": reason, "task_id": record.get("task_id"),
                "occurrence_id": record.get("id"), "task_created_at": record.get("task_created_at"),
                "triggered_at": record.get("triggered_at"), "reminder_number": number,
                "phase_started_at": phase_at, "decided_at": decision.get("decided_at"),
                "task_schedule": snapshot}}}
    return text, {"items": [item, *calls]}
