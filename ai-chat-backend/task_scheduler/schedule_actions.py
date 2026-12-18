"""Schedule management shared by chat and proactive actions."""

import re


_LIST = '查看排期'
_CANCEL = '取消'
_SKIP = '跳过'
_TASK_ID = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')


def management_instruction():
    return ('你可以查看已有查岗、提醒、手机闹钟和自主任务，或取消未来的排期。'
            f'查看写 @manage_scheduled_task {_LIST}@，彻底取消写 @manage_scheduled_task {_CANCEL} 任务编号@，'
            f'只想这一次不提醒、任务保留就写 @manage_scheduled_task {_SKIP} 任务编号@。'
            '编号取自当前排期或查询回执。')


def compile_management(instruction, *, allow_opaque_ids=False):
    parts = instruction.strip().split()
    if parts in ([_LIST], ['list']):
        return {'action': 'list'}
    if len(parts) == 2 and parts[0] in (_CANCEL, 'delete', _SKIP, 'skip_once'):
        target = parts[1]
        action = 'skip_once' if parts[0] in (_SKIP, 'skip_once') else 'delete'
        # Chat also accepts titles. Only the ID-only proactive grammar treats
        # arbitrary legacy identifiers as exact IDs.
        if _TASK_ID.fullmatch(target) or (allow_opaque_ids and len(target) <= 128):
            return {'action': action, 'task_id': target}
    return None


async def execute_management(request):
    from behavior_scheduler.tools import ManageScheduledTaskTool
    from behavior_scheduler.base_tool import ToolStatus
    result = await ManageScheduledTaskTool().execute(**request)
    success = result.status == ToolStatus.SUCCESS
    action = request.get('action')
    record = {'tool': 'manage_scheduled_task', 'parameters': request,
              'description': {'list': '查看当前排期', 'skip_once': '跳过下一次提醒'}.get(action, '取消任务排期'),
              'result': result.content or result.error or '未返回执行结果',
              'success': success, 'status': 'success' if success else 'failure',
              'delivery': 'ui_only'}
    return record, {'requested': True, 'status': record['status']}


def parse_reminder_action(raw):
    if not raw:
        return None
    if not isinstance(raw, str):
        raise ValueError('invalid_reminder_schedule_action')
    from proactive_checkup import split_output
    visible, band, request, error = split_output(raw)
    if visible.strip() or band or error or not request:
        raise ValueError('invalid_reminder_schedule_action')
    return request


async def execute_reminder_action(decision, *, session_id=''):
    """Called only after the occurrence is still live, never during generation."""
    if not isinstance(decision, dict) or not decision.get('schedule_request'):
        return []
    from proactive_checkup import schedule_request, record_list
    record, _ = await schedule_request(decision['schedule_request'], session_id=session_id)
    calls = record_list(record)
    decision['schedule_tool_calls'] = calls
    return calls
