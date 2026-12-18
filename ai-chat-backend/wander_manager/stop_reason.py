"""Short stop facts from persisted runtime causes, never generated accounts."""

def xhs_inbox_failure(activity, nodes):
    if activity.get('activity_type') not in {'check_xiaohongshu_interactions','xhs_direct_messages'} or not nodes:
        return ''
    node = nodes[-1]
    if node.get('execution_status') != 'failed':
        return ''
    from xhs_interactions.blocked import BLOCKED_REASONS
    payload = node.get('source_payload') or {}
    code = payload.get('failure_code') or node.get('execution_error')
    if code=='device_disconnected':
        subject = '评论和 @' if activity['activity_type']=='check_xiaohongshu_interactions' else '私信'
        if not payload.get('xhs_interactions') and not payload.get('batch_id'):
            return f'当时没连上 AI 的手机，这次没能查完小红书{subject}。'
    return BLOCKED_REASONS.get(code,'')


def stop_reason_text(activity, nodes):
    summary = _activity_stop(activity, nodes)
    reason = activity.get('settlement_reason')
    if nodes and reason in ('natural_stop', 'goal_reached', 'plan_horizon', 'timer_ended'):
        node = nodes[-1]
        selection = (node.get('source_payload') or {}).get('material_selection') or {}
        if activity.get('activity_type') == 'browse_bookmarks' and selection.get('reason') == 'chosen_stop':
            from .bookmark_selection import describe
            return describe('chosen_stop')
        retry = (node.get('source_payload') or {}).get('immediate_retry') or {}
        if node.get('execution_status') == 'skipped' and retry.get('last_reason'):
            return '重新选择后仍未能执行。' + retry['last_reason']
    if (activity.get('activity_type') == 'browse_xiaohongshu' and reason == 'execution_error'
            and nodes and nodes[-1].get('execution_status') in {'failed','skipped'}):
        acquired = [n for n in nodes[:-1] if n.get('execution_status') == 'succeeded']
        if acquired:
            return f'前面已取得 {len(acquired)} 篇帖子。下一篇未完成。' + summary
    if activity.get('activity_type') == 'browse_bookmarks' and nodes and reason in ('user_interrupt', 'execution_error'):
        node = nodes[-1]
        selection = (node.get('source_payload') or {}).get('material_selection') or {}
        if node.get('execution_status') == 'failed' and selection.get('status') == 'failed':
            from .bookmark_selection import describe
            detail = describe(selection.get('reason'), selection)
            return summary + detail if reason == 'user_interrupt' else detail
    return summary


def _activity_stop(activity, nodes):
    reason = activity.get('settlement_reason')
    cause = activity.get('abort_reason')
    if cause == 'not_started_after_user_interrupt':
        return '前面的活动被中断，这项活动还没开始。'
    if cause == 'not_started_after_prior_execution_error':
        return '前面的活动出了问题，这项活动还没开始。'
    if reason == 'user_interrupt':
        if cause == 'user_message':
            return '人类伙伴发来消息，活动中断了。'
        if cause == 'manual_stop':
            return '人类伙伴关闭了漫想，活动中断了。'
        if any(node.get('abort_reason') == 'process_exit' for node in nodes):
            return '后端进程退出，活动中断了。'
        return '活动收到中断请求，停下了。'
    if reason == 'execution_error':
        if inbox_reason := xhs_inbox_failure(activity,nodes):
            return inbox_reason
        if activity.get('activity_type') == 'browse_xiaohongshu':
            from .xhs_request import TASK_ERRORS
            from .xhs_readable_post import OPEN_ERRORS
            for node in reversed(nodes):
                payload = node.get('source_payload') or {}
                if message := OPEN_ERRORS.get(payload.get('status')):
                    return message
                if payload.get('failure_stage') == 'task_compilation':
                    message = TASK_ERRORS.get(payload.get('status'))
                    if message:
                        return message
        if any(node.get('abort_reason') == 'node_review_unavailable' for node in nodes):
            return '节点回顾未能完成，活动中断了。'
        return '活动执行时出了问题，中断了。'
    if reason == 'game_stop':
        return '人类伙伴结束了这次游戏邀请，活动停下了。'
    return ''
