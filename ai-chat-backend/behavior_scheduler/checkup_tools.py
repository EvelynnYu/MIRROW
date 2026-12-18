"""Explicit now/later checkup choices, shared by chat and proactive callers."""
from .base_tool import BaseTool, ToolResult, ToolStatus


class CheckupNowTool(BaseTool):
    name = 'checkup_now'
    pro_guide = '你可以现在就去看看人类伙伴。说清想了解什么、为什么想看；你可以按需要组合已开启的摄像头、手机或电脑屏幕、手机状态与健康数据。'
    wander_share_guide = '立即查岗用 @checkup_now 想了解的情况与原因@，结果会在本轮返回。'
    description = pro_guide
    flash_description = '立即查岗，按目标选用感官并返回本次观察'
    parameters_schema = {'type': 'object', 'properties': {
        'reason': {'type': 'string', 'description': '现在想了解的情况与原因'},
    }, 'required': ['reason']}

    def compile_action_text(self, instruction):
        return {'reason': instruction.strip()}

    def get_user_facing_description(self, **kwargs):
        return '现在看看人类伙伴'

    async def execute(self, **kwargs):
        from task_scheduler.checkup_actions import observe_now
        try:
            record = await observe_now(str(kwargs.get('reason') or ''), session_id=kwargs.get('_session_id', ''))
            return ToolResult(ToolStatus.SUCCESS if record['success'] else ToolStatus.FAILED,
                              record['result'], extra_data=record.get('extra_data'))
        except Exception as exc:
            return ToolResult(ToolStatus.ERROR, '', error=f'立即查岗未完成（{type(exc).__name__}）')


class ScheduleCheckupTool(BaseTool):
    name = 'schedule_checkup'
    ui_only_result = True
    pro_guide = '延时查岗。写等待分钟数、想了解的情况和原因；到点再按当时状态选感官。'
    description = pro_guide
    flash_description = '延时查岗，到指定分钟后再观察'
    parameters_schema = {'type': 'object', 'properties': {
        'delay_minutes': {'type': 'integer', 'minimum': 1, 'maximum': 1440},
        'reason': {'type': 'string', 'description': '到时想了解的情况与原因'},
    }, 'required': ['delay_minutes', 'reason']}

    def compile_action_text(self, instruction):
        from proactive_checkup import parse_checkup_instruction
        try:
            return parse_checkup_instruction(instruction)
        except ValueError:
            return None  # Natural time wording uses the existing parameter compiler.

    def get_user_facing_description(self, **kwargs):
        return '安排稍后查岗'

    async def execute(self, **kwargs):
        from proactive_checkup import schedule_request
        record, _ = await schedule_request({'delay_minutes': kwargs.get('delay_minutes'), 'reason': kwargs.get('reason')},
                                           separate_from=kwargs.get('_separate_from'))
        if not record:
            return ToolResult(ToolStatus.ERROR, '', error='查岗排期未建立', delivery='ui_only')
        return ToolResult(ToolStatus.SUCCESS if record['success'] else ToolStatus.FAILED,
                          record['result'], extra_data=record.get('extra_data'), delivery='ui_only')
