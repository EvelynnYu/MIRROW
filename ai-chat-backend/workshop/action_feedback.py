"""Known action rejections are tool replies; unexpected code failures still raise."""


class ActionRejection(ValueError):
    """Structured rejection turned into tool feedback instead of crashing a visit."""

    def __init__(self, reason, message='', **extra):
        super().__init__(reason)
        self.reason = reason
        self.message = message
        self.extra = extra


MESSAGES = {
    'explicit_completion_disposition_required':'看过当前成品后，用 finish 的 disposition 明确选择 share 或 keep；需要改进用 message。',
    'published_work_cannot_be_retracted':'这份工单已经公开。keep 表示保留当前可见性并收进收藏，不能撤回已经披露的内容。',
    '独立质检已关闭':'默认免自动质检；可用 review 主动邀请 Luna 协助检查，或用 inspect 查看作品。',
    'delivery_review_required':'当前交付组还有检查未完成或文件检查未通过；查看当前报告，或用 review 重新邀请 Luna、message/craft 返工。',
    'craft_title_required':'亲自手写新建作品时请填写标题（最多 120 字）。',
    'craft_content_invalid':'请填写要交付的完整文件正文（非空且不超过 256 KB）。',
    'craft_filename_invalid':'文件名须为单段安全名称，支持 .html/.htm/.svg/.txt/.md。',
    'craft_job_busy':'当前工单正在执行或已暂停，先处理当前状态再修订。',
    'wrong_work_order':'作品属于另一份工单；读取作品对应的原房间后再决定操作。',
    'revision_required_or_stale':'工单版本已变化或未提供；重新读取房间中的当前 revision。',
    'stale_artifact':'这份作品不属于当前待操作版本；重新读取当前房间与交付记录。',
    'current_plan_confirmation_required':'当前方案尚未确认；读取当前方案后由你决定是否确认。',
    'current_artifact_review_required':'当前工单不处于待验收阶段，或未指定作品；读取工单当前状态与实际交付。',
    'current_decision_required':'当前没有这组待答问题；重新读取房间中的待答问题。',
    'recovery_thread_required':'当前没有待核对的线程；读取房间中的最新状态。',
    'previous_execution_not_confirmed_stopped':'尚未确认原回合停止，保留现场等待技术核对；普通补充与重复确认不会解除这个卡点。',
    'bounded_browser_actions_required':'browser_actions 须为最多 16 项的动作数组；只想看静态首屏可直接省略该字段。',
    'invalid_browser_action':'browser_actions 每项仅支持字段 action、selector、value，且 action 须为 fill|click|press|expect_text|mood；只想看渲染可直接省略 browser_actions。',
    'bounded_selector_required':'browser_actions 每项须提供 1–200 字的非空 CSS selector 字符串。',
    'bounded_action_value_required':'fill/press/expect_text/mood 须提供最多 1000 字的字符串 value；click 不传 value。',
    'supported_key_required':'press 的 value 仅支持 Enter、Tab、Escape、Space。',
    'bounded_mood_fixture_required':'mood 测试须写 selector="body"，且 value 为受支持的心情族名或 unavailable。',
    'bounded_viewport_required':'viewport 须包含整数 width（320–1600）与 height（320–1200）。',
    'unknown_workshop_action':'未知工作坊动作；请按允许的 action 列表提交。',
    'explicit_pause_required_budget_needs_human_approval':'当前工单并非由 AI 主动暂停；若是额度暂停须等待人类伙伴在设置页批准追加额度，无需反复 resume。',
    'invalid_visibility':'visibility 仅支持 private 或 public。',
    'invalid_work_order':'新建工单需填写有效标题（最多 120 字）与需求正文。',
    'invalid_message':'留言内容不能为空且需在长度限制内。',
    'invalid_share_text':'赠言须为最多 2000 字的文字。',
    'displayable_entry_required':'当前交付不含可展示成品，仅含制作辅助文件，不能直接分享。',
    'artifact_unavailable':'作品文件暂时不可读取，请刷新房间状态或重新交付。',
    'artifact_changed_after_delivery':'作品交付后文件校验不一致，不能继续验收或分享。',
    'artifact_id_required':'当前工单没有唯一可定位成品，请明确填写 artifact_id。',
    'work_order_not_found':'找不到该工单 ID，请先用 list 或 works 查询真实 job_id。',
    'work_order_not_available':'该工单已删除或当前不可操作，请用 list 查看有效工单。',
    'artifact_not_found':'找不到该作品 ID，请先用 room 读取当前版本的真实 artifact_id。',
}

_KEY_REJECTIONS = {'work_order_not_found', 'work_order_not_available', 'artifact_not_found'}
_REQUIRED_FIELDS = {'job_id', 'artifact_id', 'title', 'text'}


async def execute(service, action):
    from .browser import BrowserUnavailable
    from .runner import AppServerRpcError, AppServerRequestTimeout
    try:
        return await service.action(action)
    except ActionRejection as exc:
        feedback = {
            'status': 'rejected',
            'reason': exc.reason,
            'message': exc.message or MESSAGES.get(exc.reason, exc.reason),
            **exc.extra,
        }
    except ValueError as exc:
        reason = str(exc)
        if reason not in MESSAGES:
            raise
        feedback = {'status':'rejected','reason':reason,'message':MESSAGES[reason]}
        if reason == 'current_artifact_review_required' and action.get('job_id'):
            job = service.store.job(action['job_id'])
            feedback['job_state'] = job['state']
            if job['state'] == 'accepted':
                feedback['message'] = '这份工单已由AI验收并归档，此次没有新增验收；作品仍可查看，具体升级用原单补充需求。'
        if reason == 'wrong_work_order' and action.get('artifact_id'):
            feedback['artifact_job_id'] = service.artifact(action['artifact_id'])['job_id']
    except KeyError as exc:
        key = exc.args[0] if exc.args else ''
        if key in _KEY_REJECTIONS:
            feedback = {'status': 'rejected', 'reason': key, 'message': MESSAGES[key]}
        elif key in _REQUIRED_FIELDS:
            act = action.get('action') or '?'
            feedback = {
                'status': 'rejected',
                'reason': 'missing_required_field',
                'message': f'动作 {act} 缺少必填字段 {key}；请补充后重试或先用 list/room 读取真实 ID。',
            }
        else:
            raise
    except BrowserUnavailable as exc:
        feedback = {'status':'unavailable','reason':exc.category,
                    'message':'浏览器本次未能完成检查，没有可用截图或测试结果；可稍后再次查看，不能据此判断作品坏了。'}
    except (AppServerRpcError, AppServerRequestTimeout) as exc:
        if action.get('action') != 'reconcile':
            raise
        feedback = {'status':'unavailable', 'reason':exc.category,
                    'message':'官方线程本次未能完成恢复核对，工单仍保留在技术受阻状态；没有重新开工，也没有改变你的需求或确认。'}
    return {'action_feedback':feedback}
