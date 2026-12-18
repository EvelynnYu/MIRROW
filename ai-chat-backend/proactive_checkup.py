"""Shared now/later checkup actions for proactive messages."""

from __future__ import annotations

from datetime import datetime, timedelta
import re
from typing import Any, Optional

from tool_action_protocol import extract_tool_actions, strip_tool_protocol_text


_TOOLS = ("band_touch", "checkup_now", "schedule_checkup", "manage_scheduled_task")
_CHECKUP_RE = re.compile(r"^(\d{1,4})(?:\s*(?:分钟|分|min))?\s+(.+)$", re.DOTALL)


def output_instruction(*, wander_share: bool = False) -> str:
    from task_scheduler.schedule_actions import management_instruction
    from behavior_scheduler.checkup_tools import CheckupNowTool, ScheduleCheckupTool
    if wander_share:
        immediate = CheckupNowTool.wander_share_guide
        action_format = '多个动作各写一个闭合块。'
    else:
        immediate = CheckupNowTool.pro_guide + '写 @checkup_now 想了解的情况与原因@。'
        action_format = '一条回复可组合立即查岗、延时查岗和其他工具，每个动作各写一个闭合块。'
    return (
        '\n' + immediate
        + ScheduleCheckupTool.pro_guide + '写 @schedule_checkup 分钟数 想了解的情况与原因@（1–1440 分钟）。'
        + management_instruction() + action_format
    )


def parse_checkup_instruction(instruction):
    match = _CHECKUP_RE.fullmatch(instruction.strip())
    if not match:
        raise ValueError('invalid_checkup_request')
    minutes, reason = int(match.group(1)), match.group(2).strip()
    if not 1 <= minutes <= 1440 or not reason:
        raise ValueError('invalid_checkup_request')
    return {'delay_minutes': minutes, 'reason': reason}


def split_output(
    content: str,
) -> tuple[str, Optional[dict[str, Any]], Optional[dict[str, Any]], str]:
    """Strip trailing actions and accept at most one of each known type."""
    raw = str(content or "")
    directives = extract_tool_actions(raw, _TOOLS)
    if not directives:
        # Keep the band-only legacy TOOL_CALL compatibility during deployment.
        from proactive_band_touch import split_output as split_band
        visible, band_request, error = split_band(raw)
        return visible, band_request, None, error

    visible = strip_tool_protocol_text(raw, _TOOLS)
    if len({item.tool for item in directives}) != len(directives):
        return visible, None, None, "multiple_actions"

    band_request = None
    requests = []
    for directive in directives:
        if directive.tool == "band_touch":
            params = {"note": directive.instruction} if directive.instruction else {}
            band_request = {"tool": "band_touch", "parameters": params}
        elif directive.tool == 'manage_scheduled_task':
            from task_scheduler.schedule_actions import compile_management
            request = compile_management(directive.instruction, allow_opaque_ids=True)
            if request is None:
                return visible, None, None, 'invalid_schedule_management'
            requests.append(request)
        elif directive.tool == 'checkup_now':
            if not directive.instruction.strip():
                return visible, None, None, "invalid_checkup_request"
            requests.append({'action': 'now', 'reason': directive.instruction.strip()})
        else:
            try:
                requests.append(parse_checkup_instruction(directive.instruction))
            except ValueError:
                return visible, None, None, "invalid_checkup_request"
    checkup_request = requests[0] if len(requests) == 1 else ({'actions': requests} if requests else None)
    return visible, band_request, checkup_request, ""


async def schedule_request(
    request: Optional[dict[str, Any]],
    *, session_id: str = '', separate_from=None,
) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    """Create or manage one schedule; task execution owns future sensing."""
    if request is None:
        return None, {"requested": False, "status": "not_requested"}
    if isinstance(request.get('actions'), list):
        records, audits = [], []
        for item in request['actions']:
            try:
                record, audit = await schedule_request(item, session_id=session_id, separate_from=separate_from)
            except Exception as exc:
                name = 'manage_scheduled_task' if item.get('action') in {'list', 'delete'} else 'schedule_checkup'
                record = {'tool': name, 'status': 'failure', 'success': False,
                          'result': '本项操作未完成', 'error': type(exc).__name__}
                audit = {'requested': True, 'status': 'failure'}
            records.extend(record_list(record))
            audits.append(audit)
        return records, {'requested': True, 'status': 'success' if all(a.get('status') == 'success' for a in audits) else 'partial', 'actions': audits}
    if request.get('action') == 'now':
        try:
            from task_scheduler.checkup_actions import observe_now
            record = await observe_now(str(request.get('reason') or ''), session_id=session_id)
            return record, {'requested': True, 'status': record['status']}
        except Exception as exc:
            record = {'tool': 'checkup_now', 'description': '现在看看人类伙伴', 'success': False,
                      'status': 'failure', 'result': '立即查岗未完成', 'error': type(exc).__name__}
            return record, {'requested': True, 'status': 'failure'}
    if request.get('action') in {'list', 'delete'}:
        from task_scheduler.schedule_actions import execute_management
        return await execute_management(request)
    minutes = request.get("delay_minutes")
    reason = str(request.get("reason") or "").strip()
    if (isinstance(minutes, bool) or not isinstance(minutes, int)
            or not 1 <= minutes <= 1440 or not reason):
        return None, {"requested": True, "status": "rejected"}

    from task_scheduler.manager import get_global_task_manager
    from task_scheduler.models import TaskCreateRequest

    from task_scheduler.database import ScheduleOverlap, create_self_task_once
    when = datetime.now() + timedelta(minutes=minutes)
    manager = get_global_task_manager()
    try:
        task, created = create_self_task_once(TaskCreateRequest(
            title=f"查岗：{reason[:32]}",
            description="K 自主安排的一次定时查岗",
            reason=reason,
            task_type="self_task",
            trigger_type="datetime",
            trigger_config={"datetime": when.isoformat()},
            notify_method=["message"],
            message_content="这次查岗没有取得可确认的实时结果。",
            is_ai_generated=True,
            created_by="ai",
            execution_prompt=(
                f"这是你之前自主安排的查岗，原因：{reason}。"
                "先读取此刻新鲜的状态事实，按信息缺口选择 eyes、check_phone、"
                "take_screenshot 或 band；需要屏幕内容时才截图。"
                "只根据本次真正取得并分析的证据回复人类伙伴，失败或未知就明确说不知道。"
            ),
            max_rounds=2,
            trigger_window_seconds=300,
        ), separate_from=separate_from)
    except ScheduleOverlap as exc:
        return {'tool': 'schedule_checkup', 'success': False, 'status': 'failure',
                'result': str(exc), 'error': str(exc)}, {'requested': True, 'status': 'failure'}
    except Exception as exc:
        return {'tool': 'schedule_checkup', 'success': False, 'status': 'failure',
                'result': '延时查岗排期未建立', 'error': type(exc).__name__}, {
                    "requested": True, "status": "failure", "error": type(exc).__name__}

    # The task is already durable. A failed UI refresh must not make creation
    # look like a failure (or invite a duplicate retry).
    if created:
        try:
            await manager.broadcast_update()
        except Exception:
            pass

    record = {
        "tool": "schedule_self_task",
        "description": f"安排了 {minutes} 分钟后的一次查岗" if created else "沿用已有查岗排期",
        "result": f"已安排在 {when.strftime('%m月%d日 %H:%M')} 执行" if created else f"已安排「{task.title}」，沿用原排期。",
        "success": True,
        "status": "success",
        "delivery": "ui_only",
        "extra_data": {"task_id": task.id},
    }
    from task_scheduler.reminder_presentation import schedule_receipt
    record['extra_data'].update(schedule_receipt(task, 'created' if created else 'existing'))
    return record, {"requested": True, "status": "success", "task_id": task.id}


def record_list(value):
    """Single-action legacy callers and a current batch share one receipt shape."""
    from uuid import uuid4
    from time_utils import now_iso
    records = value if isinstance(value, list) else ([value] if value else [])
    for record in records:
        record.setdefault('event_id', f'tool_event:{uuid4()}')
        record.setdefault('completed_at', now_iso())
    return records
