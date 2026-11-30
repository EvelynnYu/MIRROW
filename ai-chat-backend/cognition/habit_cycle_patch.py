"""Apply one failed-claim patch; accepted claims come only from frozen input."""
import copy
import json

from .habit_cycle_io import Pending

CONTRACT = '''这是本请求唯一一次局部修正。完整原始材料和旧栏目保持不变。
只为 failed_cases 返回 claim_patches，每个失败 case.id 恰好一项：
{"claim_patches":[{"id":"失败 case.id","action":"revise|withdraw|defer","reason":"具体处理原因","claim":{"t":目标编号,"claim":"同目标内保留条件的完整连续旧文","evidence":[{"n":消息编号}]}}]}。
revise 补齐原认识证据或保留条件地收窄，claim 使用初提取的格式，随后仍须独立审核。
withdraw 表示本次没有可支持的修正；defer 表示仍需处理。两者只写 id、action、reason，不填 claim。
已通过的认识由程序从原件保留，无需重写。每个失败项最多返回一个修正，不能换成无关问题。
撤回只影响本次候选，不删除或认证旧书；全部候选撤回后仍须完整情境审核材料不足。'''


def assemble(raw, before, checks, choices):
    """Return the existing local report/disposition format without model rewrites."""
    from wander_manager.flash_structured import parse_json_object
    try:
        value = parse_json_object(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError) as exc:
        raise Pending('cycle_patch_json') from exc
    patches = value.get('claim_patches') if isinstance(value, dict) else None
    failed = {r['id'] for r in before if checks[r['id']]['verdict'] != 'supported'}
    ids = [p.get('id') for p in patches if isinstance(p, dict)] if isinstance(patches, list) else []
    if (not isinstance(patches, list) or len(ids) != len(patches)
            or any(not isinstance(i, str) for i in ids) or len(set(ids)) != len(ids)
            or set(ids) != failed):
        raise Pending('cycle_patch_coverage')
    by_id = {p['id']: p for p in patches}
    claims, dispositions = [], []
    for old in before:
        accepted = old['id'] not in failed
        patch = by_id.get(old['id'], {})
        action = 'retain' if accepted else patch.get('action')
        reason = 'Preserved accepted original by program.' if accepted else patch.get('reason')
        if action not in {'retain', 'revise', 'withdraw', 'defer'} or (not accepted and action == 'retain'):
            raise Pending('cycle_patch_action')
        if not isinstance(reason, str) or not reason.strip():
            raise Pending('cycle_patch_reason')
        expected_fields = {'id', 'action', 'reason', *({'claim'} if action == 'revise' else set())}
        if not accepted and set(patch) != expected_fields:
            raise Pending('cycle_patch_fields')
        disposition = {'id': old['id'], 'action': action, 'reason': reason}
        if action != 'withdraw':
            if action == 'revise':
                claim = copy.deepcopy(patch['claim'])
            else:
                target = next(i for i, c in enumerate(choices, 1) if c['target'] == old['target'])
                claim = {'t': target, 'claim': old['statement'],
                         'evidence': copy.deepcopy(old['selected_evidence'])}
            claims.append(claim)
            disposition['claim_index'] = len(claims)
        dispositions.append(disposition)
    return json.dumps({'habit_reviews': [{'q': 1,
        'outcome': 'supported_no_change' if claims else 'insufficient',
        'claims': claims, 'sources': []}], 'claim_dispositions': dispositions}, ensure_ascii=False)
