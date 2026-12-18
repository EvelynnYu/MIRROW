"""Immediate checkups use the existing observer, without a schedule or delivery."""
from uuid import uuid4

from time_utils import now_iso


async def observe_now(reason: str, *, session_id: str = '') -> dict:
    if not reason.strip():
        raise ValueError('missing_checkup_goal')
    from behavior_scheduler import get_global_scheduler
    from behavior_scheduler.execution_context import get_request_identity
    from behavior_scheduler.checkup_sources import build_checkup_tools
    from .models import ScheduledTask
    from .self_task_executor import execute_with_tools
    from .self_task_generation import generate_self_task_reply
    from .manager import get_global_task_manager

    scheduler = await get_global_scheduler()
    session_id = session_id or get_request_identity()[0] or get_global_task_manager()._current_session_id or ''
    if not session_id:
        raise ValueError('missing_checkup_session')
    timestamp = now_iso()
    # An execution descriptor only: never create_task, notify or a pending alarm.
    task = ScheduledTask(id=f'immediate_checkup:{uuid4()}', title='立即查岗',
        task_type='self_task', trigger_type='immediate', trigger_config={},
        reason=reason, execution_prompt=reason, created_by='ai',
        created_at=timestamp, updated_at=timestamp)
    result = await execute_with_tools(task,
        tools=build_checkup_tools(scheduler.tools),
        call_pro_func=generate_self_task_reply,
        session_id=session_id)
    result = result if isinstance(result, dict) else {'message': str(result or '')}
    checkup = dict(result.get('checkup') or {})
    checkup['origin'] = 'immediate'
    items = checkup.get('items') or []
    success = any(item.get('status') == 'success' for item in items)
    labels = {'success': '已取得', 'partial': '部分结果', 'failure': '未取得', 'skipped': '未执行'}
    source_summary = '；'.join(f"{item.get('description') or item.get('tool') or '感官'}：{labels.get(item.get('status'), '未确认')}" for item in items)
    message = result.get('message') or '本次查岗没有取得可确认的结果。'
    if source_summary:
        message += '\n来源：' + source_summary
    return {'tool': 'checkup_now', 'description': '现在看看人类伙伴',
        'parameters': {'reason': reason}, 'result': message,
        'success': success, 'status': 'success' if success else 'failure',
        'delivery': 'model', 'event_id': f'tool_event:{uuid4()}', 'completed_at': now_iso(),
        'extra_data': {'checkup': checkup}}
