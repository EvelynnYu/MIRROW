"""Describe only the observations and mutations confirmed by the visit."""
from collections.abc import Mapping


def visit_fact(evidence, parameters, *, success):
    if not isinstance(evidence, Mapping) or not evidence:
        return ''
    requested_action = parameters.get('action') or 'review'
    action = evidence.get('action') or requested_action
    problem = evidence.get('barrier') or evidence.get('error') or evidence.get('reason')
    if problem == 'decision_failed':
        problem = '选择下一步时未取得有效决定'
    if not success:
        outcome = '共域操作未完成' + (f'（{problem}）' if problem else '')
        if not evidence.get('node_count'):
            return outcome
    else:
        outcome = ''
    if requested_action == 'review':
        fact = str(evidence.get('summary') or '').partition('。本次感想：')[0].rstrip('。')
        if fact:
            return '。'.join(filter(None, (fact, outcome)))
    site = evidence.get('site_name') or '共域'
    verbs = {'like': '点赞', 'post': '发布动态', 'comment': '发表评论', 'forward': '转发动态',
             'delete': '删除动态', 'set_visibility': '调整动态可见性', 'nickname': '修改网名',
             'review': '浏览动态', 'none': '只阅读'}
    verb = verbs.get(action, '查看动态')
    if evidence.get('idempotent_replay') or evidence.get('existing') or evidence.get('changed') is False or evidence.get('deleted') is False:
        return f'{site}：{verb}，沿用已有状态'
    if action in {'set_visibility', 'post'} and evidence.get('visibility') in {'public', 'private'}:
        verb += '（公开）' if evidence['visibility'] == 'public' else '（本家可见）'
    if action == 'nickname' and evidence.get('nickname'):
        verb += f'为「{evidence["nickname"]}」'
    if success and requested_action == action and action in {'post', 'comment', 'forward'}:
        content = str(parameters.get('content') or '').strip()
        if content:
            verb += '「' + content[:80] + ('…' if len(content) > 80 else '') + '」'
    return '。'.join(filter(None, (f'{site}：{verb}', outcome)))
