"""Actions AI selected while reading this post. Each domain owns its write receipt."""


async def apply(store, node_id, review, activity):
    if not activity or activity.get('activity_type') != 'browse_xiaohongshu':
        return
    from .favorites import set_favorite
    from .forward import forward
    from xhs_interactions.post_comments import apply_review
    def active():
        current = store.get_activity(activity['activity_id'])
        return current and not current.get('interrupt_requested')

    refs = (store.get_node(node_id) or {}).get('side_effect_refs') or {}
    if review.keep_post and not refs.get('xhs_post_action') and active():
        try:
            session = store.get_run(activity['run_id'])['session_id']
            result = await set_favorite(session, node_id, True, path=store.db_path,
                                        request_id='wander-keep:' + node_id)
            receipt = dict(result, status='completed', platform='xiaohongshu')
        except Exception as exc:
            receipt = {'status':'error', 'error': str(exc) if isinstance(exc, ValueError) else type(exc).__name__}
        store.merge_node_side_effect_refs(node_id, {'xhs_post_action':receipt})
    await apply_review(store, node_id, review, activity)
    if review.share_to_user and not refs.get('xhs_forward_result') and active():
        try:
            session = store.get_run(activity['run_id'])['session_id']
            await forward(session, node_id, path=store.db_path)
            receipt = {'status':'verified'}
        except Exception as exc:
            receipt = {'status':'unconfirmed', 'error':type(exc).__name__}
        store.merge_node_side_effect_refs(node_id, {'xhs_forward_result':receipt})


def action_facts(node):
    refs = node.get('side_effect_refs') or {}
    facts = []
    if favorite := refs.get('xhs_post_action'):
        if favorite.get('status') != 'completed':
            if favorite.get('error') == 'post_reopen_identity_unavailable':
                facts.append('收藏未执行（缺少原帖定位信息）')
            else:
                facts.append('收藏未确认')
        elif favorite.get('platform') == 'xiaohongshu':
            facts.append('已在小红书收藏' if favorite.get('changed') else '已在小红书收藏夹里')
        else:
            facts.append('已在本地留帖')
    if share := refs.get('xhs_forward_result'):
        facts.append('已转发到人类伙伴的小红书私信' if share.get('status') == 'verified' else '私信转发未确认')
    return facts


def reading_outcome(nodes):
    from xhs_interactions.context import brief as interaction_fact
    from wander_manager.xhs_readable_post import OPEN_ERRORS
    lines = []
    partial = False
    for node in nodes:
        payload = node.get('source_payload') or {}
        if node.get('execution_status') == 'succeeded':
            title = payload.get('title')
            if not title:
                continue
            received = (node.get('side_effect_refs') or {}).get('xhs_material_received')
            actions = action_facts(node)
            refs = node.get('side_effect_refs') or {}
            if (refs.get('xhs_post_action') and refs['xhs_post_action'].get('status') != 'completed' or
                    refs.get('xhs_forward_result') and refs['xhs_forward_result'].get('status') != 'verified'):
                partial = True
            comment = refs.get('xhs_comment_result')
            if comment:
                actions.append(interaction_fact(comment.get('context') or comment, reference=False))
                if comment.get('status') != 'published':
                    partial = True
            lines.append(('读了' if received else '取得') + '《' + title + '》' +
                         ('，' + '，'.join(actions) if actions else '') + '。')
        elif node.get('execution_status') == 'failed' or payload.get('status') in OPEN_ERRORS:
            lines.append('这篇未完成。' + OPEN_ERRORS.get(payload.get('status'), '未取得可核实的帖子内容。'))
            partial = True
    return lines, partial
