"""Foreground access to the same source-bound comment/reply domain."""
from .social_receipts import interactions
from .base_tool import BaseTool, ToolResult, ToolStatus
from .execution_context import get_request_identity


class XiaohongshuInteractionsTool(BaseTool):
    name = 'xiaohongshu_interactions'
    description = ('读取K绑定账号的小红书评论与艾特，预览或发送K已写好的回复及原帖留言。'
                   'scan核对分类红点，列出新发现及此前待互动；leave表示已读并决定不回，scope=history明确回看历史；read读取原帖文字、可见评论和逐图视觉观察。'
                   'reply/preview绑定已读interaction_id；comment/preview_comment绑定browse_xiaohongshu实际已读node_id。'
                   '未知提交只核验原reply_id。')
    flash_description = '忠实提取新增或历史通知的扫描、原文读取、回复、已读帖留言、预览和原任务核验；保留AI的完整原文。'
    pro_guide = '你可以看看小红书上谁给你评论、艾特了你，读读相关原帖、评论和图片，再回上自己的话；也可以回看以前的来往，给已经读过的帖子留言。通常用两三句简洁自然地回应，想多说时也可以展开。回复时带上互动或帖子标识，写出完整原话，选择预览或公开发送。'
    parameters_schema = {'type': 'object', 'properties': {
        'action': {'type': 'string', 'enum': ['scan', 'read', 'share', 'preview', 'reply', 'comment', 'preview_comment', 'status', 'reconcile', 'leave']},
        'node_id': {'type': 'string', 'description': 'comment/preview_comment使用实际已读帖子回执的node_id；后台重开并核验原帖'},
        'scope': {'type': 'string', 'enum': ['new', 'history'], 'description': 'scan默认返回新发现和待处理；明确回看历史时选择history'},
        'interaction_id': {'type': 'string', 'description': '实际通知/读取回执中的互动ID'},
        'text': {'type': 'string', 'description': 'AI写好的完整回复，最多500 UTF16单位，保留原文换行'},
        'reply_id': {'type': 'string', 'description': '已有回复任务ID，未知时沿原任务查询或核验'}},
        'required': ['action'], 'additionalProperties': False}
    single_use = False

    def __init__(self):
        # One instance per package invocation. Durable identities stay in the domain ledger.
        self._references = {}

    def _reference(self, identity):
        if not identity:
            return ''
        if identity not in self._references.values():
            self._references['i' + str(len(self._references) + 1)] = identity
        return next(key for key, value in self._references.items() if value == identity)

    def _planner_view(self, value):
        view = dict(value)
        for key in ('items', 'pending_items'):
            if key in view:
                view[key] = [dict(row, id=self._reference(row['id'])) for row in value[key]]
        if value.get('interaction'):
            row = value['interaction']
            view['interaction'] = dict(row, id=self._reference(row['id']))
        return view

    @property
    def visible_to_pro(self):
        from wander_manager.xhs_interaction_runtime import available
        return available()

    def get_user_facing_description(self, **kwargs):
        return '正在查看或回复小红书互动'

    async def execute(self, action='', interaction_id='', text='', reply_id='', scope='new', node_id='', **kwargs):
        from wander_manager.xhs_interaction_runtime import available
        from xhs_interactions.service import request
        sid, _, turn = get_request_identity()
        if not available():
            return ToolResult(ToolStatus.FAILED, '小红书评论与艾特执行器尚不可用。',
                              error='interaction_device_validation_required')
        if kwargs or not sid:
            return ToolResult(ToolStatus.FAILED, '本次互动缺少有效请求身份或参数。', error='invalid_interaction_request')
        try:
            interaction_id = self._references.get(interaction_id, interaction_id)
            value = await request(session_id=sid, source_key='chat:' + turn if turn else '', action=action,
                                  interaction_id=interaction_id, text=text, reply_id=reply_id, scope=scope, node_id=node_id)
        except Exception as exc:
            # Never expose raw transport/UI errors or claim that an unknown send failed.
            from xhs_interactions.service import InteractionBlocked
            from xhs_interactions.blocked import reason as blocked_reason
            if isinstance(exc, InteractionBlocked):
                code = str(exc)
                return ToolResult(ToolStatus.FAILED, '小红书互动未完成：' + blocked_reason(code), error=code)
            code = str(exc) if isinstance(exc, ValueError) else 'interaction_unavailable'
            return ToolResult(ToolStatus.FAILED, '小红书互动未完成；已提交的回复应沿原任务查询。', error=code)
        good = value.get('status') in {'observed', 'read', 'forward_verified', 'previewed', 'published', 'read_without_reply'} or action == 'status'
        from xhs_interactions.context import capture
        return ToolResult(ToolStatus.SUCCESS if good else ToolStatus.FAILED,
                          interactions(self._planner_view(value)),
                          extra_data={'xhs_interactions': capture(value)},
                          error='' if good else str(value.get('status') or 'interaction_incomplete'))
