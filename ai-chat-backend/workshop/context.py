"""Pure source-backed projection of frozen workshop cards."""
import json
import re


def _status_cards(row):
    """Match the fixed producer receipt, independently of mutable side stores."""
    if row.get('role') != 'event' or row.get('event_type') != 'workshop_event':
        return []
    calls = row.get('tool_calls') or []
    if isinstance(calls, str):
        try:
            calls = json.loads(calls)
        except ValueError:
            return []
    cards = []
    for call in calls if isinstance(calls, list) else []:
        extra = call.get('extra_data') if isinstance(call, dict) else None
        card = extra.get('workshop') if isinstance(extra, dict) else None
        if (isinstance(card, dict) and call.get('tool') == 'workshop'
                and isinstance(card.get('receipt_id'), str) and card['receipt_id']
                and row.get('message_id') == 'notification:workshop_event:' + card['receipt_id']
                and isinstance(card.get('job_id'), str)
                and re.fullmatch(r'[0-9a-f]{32}', card['job_id'])):
            cards.append(card)
    return cards


def is_technical_status(row):
    """Recognize frozen budget telemetry, without inferring behavior from prose."""
    cards = _status_cards(row)
    return bool(cards) and all(card.get('kind') in
                              {'budget_calibration', 'budget_paused', 'usage_reconciled'} for card in cards)


def resource_subject(row):
    """Identify a recorded job outcome, which does not establish a person action."""
    subjects = ['workshop_job:' + card['job_id'] for card in _status_cards(row)
                if card.get('kind') == 'failed']
    return subjects[0] if subjects and len(set(subjects)) == 1 else ''


def action_actors(row):
    """Actor evidence from this producer's immutable invitation visit card."""
    if row.get('role') != 'event' or row.get('event_type') != 'workshop_event':
        return ()
    if not str(row.get('message_id') or '').startswith('notification:workshop_event:'):
        return ()
    from .action_evidence import card_actors
    for card in _status_cards(row):
        actors = card_actors(card)
        if actors:
            return actors
    calls = row.get('tool_calls') or []
    if isinstance(calls, str):
        try:
            calls = json.loads(calls)
        except ValueError:
            return ()
    for call in calls if isinstance(calls, list) else []:
        extra = call.get('extra_data') if isinstance(call, dict) else None
        card = extra.get('workshop') if isinstance(extra, dict) else None
        if (isinstance(card, dict) and card.get('kind') in
                {'visit_started', 'visit_finished', 'visit_failed', 'visit_interrupted'}
                and card.get('source') == 'ui_action' and card.get('id')
                and card.get('id') == card.get('invitation_message_id')):
            return ('k',)
    return ()


_COMPACT_SKIP_KINDS = frozenset({
    'budget_calibration', 'usage_reconciled', 'quality_queued',
    'quality_report', 'desktop_waiting',
})

_COMPACT_KIND_LABELS = {
    'visit_started': '开始来访',
    'visit_finished': '来访结束',
    'visit_failed': '来访中断',
    'visit_interrupted': '来访中断',
    'accepted': '已接单',
    'plan': '收到方案',
    'confirmed': '确认工单',
    'modified': '补充需求',
    'inspiration_added': '补充灵感',
    'decision_required': '待回答问题',
    'decision_answered': '已回复问题',
    'ready': '成品待验收',
    'accepted_work': '已验收',
    'artifact_shared': '提交成品',
    'published': '公开作品',
    'cabinet_visited': '看了作品柜',
    'work_opened': '打开了作品',
    'budget_paused': '额度不足暂停',
    'quality_blocked': '质检暂停等待',
    'failed': '制作失败',
    'recovery_required': '等待处理卡点',
    'resource_approval': '批准延长工作',
}

_COMPACT_REASON_MAP = {
    'calibration_required': '等待额度校准',
    'calibration_reset': '额度窗口已重置，待重新校准',
    'calibration_unavailable': '暂无法核对剩余额度',
}

_COMPACT_BOILERPLATE_RES = (
    re.compile(r'；现在可查看讨论、作品并补充灵感。?'),
    re.compile(r'。?浏览记录不代表验收或喜欢。?'),
    re.compile(r'；?工单与现场保留。?'),
    re.compile(r'；?实际动作按原记录保留。?'),
    re.compile(r'；原方案保留在历史，新一轮方案由\s*(?:AI|你)\s*确认。?'),
    re.compile(r'，原验收作品保留，新方案仍由\s*(?:AI|你)\s*确认。?'),
    re.compile(r'；按现有确认和开工条件继续，扩大范围仍重新讨论方案。?'),
    re.compile(r'；原方案确认保留，回答后按开工条件继续。?'),
    re.compile(r'\s*方案确认保留，停止重复邀请，修复执行卡点后再恢复。?'),
    re.compile(r'；(?:空闲后|条件恢复后)自动续跑(?:，不追加额度)?。?'),
    re.compile(r'；样本不足不强停正常交付，不额外空跑。?'),
)


def _clean_compact_detail(kind, detail):
    """Strip defensive workshop boilerplate while keeping factual outcomes intact."""
    text = str(detail or '').strip()
    if not text:
        return ''
    if text in _COMPACT_REASON_MAP:
        return _COMPACT_REASON_MAP[text]
    if text in {
        '这次工作坊合作已完成。',
        '这次工作坊来访已结束。',
        '这次工作坊来访已结束；实际动作按原记录保留。',
    }:
        return ''
    if text == '人类伙伴的快捷邀请已保存，AI 正在来访工作坊。':
        return '收到人类伙伴邀请，正在去工作坊'
    text = text.replace('AI 完成这次工作坊来访：', '')
    text = text.replace('本次短等因超时或排队结束，进展留待后续来访。', '（短等超时，进展待下次继续）')
    for pat in _COMPACT_BOILERPLATE_RES:
        text = pat.sub('', text)
    if kind == 'cabinet_visited':
        text = re.sub(r'^人类伙伴来参观作品柜了，这是第\s*(\d+)\s*次；参观时间\s*', r'第 \1 次，', text)
    text = re.sub(r'\s+', ' ', text).strip(' ；，')
    if text and text.endswith(('：', '，')):
        text = text.rstrip('：，')
    return text


def _compact_workshop_fact(card):
    from context_builder.text_utils import _redact_tool_fact
    kind = str(card.get('kind') or '')
    if kind in _COMPACT_SKIP_KINDS:
        return ''
    is_private = card.get('visibility') == 'private'
    kind_label = _COMPACT_KIND_LABELS.get(kind, kind or '进度更新')
    title = 'AI 的保密工单' if is_private else _redact_tool_fact(str(card.get('title') or '工作坊工单')[:80])
    raw_detail = '' if is_private else str(card.get('summary') or card.get('reason') or '').strip()
    detail = _clean_compact_detail(kind, _redact_tool_fact(raw_detail))
    if len(detail) > 220:
        detail = detail[:220].rstrip() + '…'
    if kind in ('visit_started', 'visit_finished', 'visit_failed', 'visit_interrupted') and title in (
        'AI 的工作坊来访', '工作坊来访', '工作坊工单', ''
    ):
        header = '[工作坊记录] 开始来访工作坊' if kind == 'visit_started' else f'[工作坊记录] 工作坊{kind_label}'
    elif kind == 'cabinet_visited' and title in ('作品柜', ''):
        header = '[工作坊记录] 人类伙伴看了作品柜'
    else:
        header = f'[工作坊记录] 「{title}」· {kind_label}'
    parts = [header]
    if detail:
        parts.append(detail)
    if kind in ('artifact_shared', 'accepted_work', 'published') and not is_private:
        names = [
            _redact_tool_fact(str(item.get('name') or item.get('kind') or '').strip())
            for item in (card.get('artifacts') or [])[:6]
            if isinstance(item, dict) and (item.get('name') or item.get('kind'))
        ]
        if names:
            parts.append('成品：' + '、'.join(names))
    result = '：'.join(parts[:2]) if len(parts) >= 2 else parts[0]
    if len(parts) > 2:
        result += '（' + '；'.join(parts[2:]) + '）'
    if isinstance(card.get('experience'), dict):
        from .experience import project
        fact = project(card['experience'])
        if fact:
            from context_builder.provider_event_humanizer import compact_workshop_event_text
            fact_text = _redact_tool_fact(fact)
            cleaned_fact = compact_workshop_event_text('[工作坊记录]\n' + fact_text)
            fact_text = cleaned_fact[len('[工作坊记录]'):].lstrip('\n ').strip() if cleaned_fact.startswith('[工作坊记录]') else cleaned_fact.strip()
            if len(fact_text) > 300:
                fact_text = fact_text[:300].rstrip() + '…'
            if fact_text:
                result += '\n' + fact_text
    return result


def event_fact(row, *, compact: bool = False):
    from context_builder.text_utils import _redact_tool_fact
    calls = row.get('tool_calls') or row.get('toolCalls') or []
    if isinstance(calls, str):
        try:
            calls = json.loads(calls)
        except ValueError:
            return ''
    for call in calls if isinstance(calls, list) else []:
        extra = call.get('extra_data') if isinstance(call, dict) else None
        card = extra.get('workshop') if isinstance(extra, dict) else None
        if not isinstance(card, dict):
            continue
        if card.get('visibility') == 'private':
            card = {key: value for key, value in card.items() if key in ('kind', 'title', 'timestamp', 'job_id', 'tokens', 'token_cap', 'visibility')}
            card['title'] = 'AI 的保密工单'
            card['summary'] = '保密工单有进展，内容尚未公开。'
        if compact:
            return _compact_workshop_fact(card)
        fields = {key: card[key] for key in ('kind', 'title', 'timestamp', 'source', 'invitation_message_id',
                  'job_id', 'revision', 'summary', 'reason', 'brief', 'plan', 'actions', 'tokens', 'token_cap', 'budget_summary') if key in card}
        if card.get('kind') == 'artifact_shared' and card.get('visibility') != 'private':
            fields['artifacts'] = [{key: row[key] for key in ('id','name','revision','kind','summary') if key in row}
                                   for row in card.get('artifacts',[])[:8]]
        if isinstance(card.get('memory_action'), dict) and card['memory_action'].get('version') == 1:
            fields.update({key: card[key] for key in ('memory_action', 'text', 'message_seq', 'plan_version', 'artifact_id') if key in card})
        result = '[工作坊客观事件；来访与工单进度分别记录] ' + _redact_tool_fact(fields)
        if isinstance(card.get('experience'), dict):
            from .experience import project
            fact = project(card['experience'])
            if fact:
                result += '\n' + fact
        return result
    return ''
