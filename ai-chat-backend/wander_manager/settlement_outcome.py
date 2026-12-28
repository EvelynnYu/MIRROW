"""Execution-bound settlement accounts. No prose is evidence of an action."""
from .runtime_models import SettlementReason


def unexecuted(activity, nodes, reason):
    # Sleep has a real timer instead of nodes. An external-signal wait by
    # itself is not proof that an action completed.
    if (activity.get('activity_type') == 'sleep'
            and reason == SettlementReason.TIMER_ENDED
            and activity.get('timer_ends_at')):
        return False
    # A planned/running/aborted row alone is not an action. Use the same
    # admitted-material boundary as the frozen experience consumers. Failed
    # observations remain materials, including their unavailable-source facts.
    from memory_v2.experience_contract import snapshot
    return snapshot(dict(activity, retained_impression='', retained_node_ids=[]), nodes)['operational_only']


def constrain_unexecuted(decision, activity, nodes, reason):
    """Keep scheduling intact, but an empty activity acquires no experience."""
    if not unexecuted(activity, nodes, reason):
        return decision
    from .runtime_decision_adapters import EmotionEffect
    no_new = (activity.get('activity_type') == 'check_xiaohongshu_interactions' and bool(nodes)
              and all(n.get('execution_status') == 'skipped'
                      and (n.get('source_payload') or {}).get('status') == 'no_pending_interactions'
                      for n in nodes))
    decision.summary = ('没有新评论或艾特，本次查看已结束。' if no_new
                        else '本次尚未执行就结束了，没有新增经历。')
    if reason == SettlementReason.EXECUTION_ERROR:
        from .stop_reason import stop_reason_text, xhs_inbox_failure
        stop = stop_reason_text(activity, nodes)
        if stop and stop != '活动执行时出了问题，中断了。':
            decision.summary = stop
        elif inbox_msg := xhs_inbox_failure(activity, nodes):
            decision.summary = inbox_msg
    if activity.get('activity_type') == 'browse_bookmarks' and nodes and reason != SettlementReason.USER_INTERRUPT:
        selection = (nodes[-1].get('source_payload') or {}).get('material_selection') or {}
        if selection.get('reason'):
            from .bookmark_selection import describe
            decision.summary = describe(selection['reason'], selection)
    if activity.get('activity_type') == 'sleep' and reason == SettlementReason.USER_INTERRUPT:
        decision.summary = ('人类伙伴发来消息，这次休息中断了。' if activity.get('abort_reason') == 'user_message'
                            else '这次休息中断了。')
    if activity.get('activity_type') == 'browse_xiaohongshu' and any(
            n.get('execution_error') == 'profile_not_found' for n in nodes):
        decision.summary = '在小红书搜索了账号，没有找到能核对的主页，这次没读到帖子。'
    decision.retained_impression = ''
    decision.retained_node_ids = []
    decision.purpose_outcome = None
    decision.emotion_effect = EmotionEffect()
    decision.share = False
    return decision
