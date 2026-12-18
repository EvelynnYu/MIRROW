"""Read-only card view over the same context boundary and real request evidence."""
import json

from context_builder.event_history_adapter import adapt_history_for_context
from context_inspection import observed_event_views, redact


def _receipt_row(message_id, event_id='', *, reader=None):
    if reader is None:
        from event_chronicle import get_global_chronicle
        reader=get_global_chronicle().get_message_by_msg_id
    row=reader(event_id) if event_id else None
    row=row or reader(message_id)
    if not row:return None
    row=dict(row)
    calls=row.get('tool_calls') or []
    if isinstance(calls,str):calls=json.loads(calls)
    if event_id:
        calls=[c for c in calls if c.get('event_id')==event_id]
        if not calls:return None
        if row.get('event_type')!='wander_activity':
            row.update(role='event',event_type='tool_event',content='',tool_calls=calls,message_id=event_id)
    if not calls:return None
    return row, calls


def context_view(message_id, event_id='', *, reader=None):
    resolved = _receipt_row(message_id, event_id, reader=reader)
    if resolved is None:
        return None
    row, calls = resolved
    previews=[]
    for level,label in [('daily','主聊天历史'),('experience','漫想历史')]:
        projected=adapt_history_for_context([row],wander_level=level,for_provider=True,
                                            compact_linked_shopping=False)
        texts=[str(r.get('content') or '') for r in projected if r.get('event_type') in {'tool_event','wander_activity'}]
        # Older attached receipts remain assistant history; Builder adds their
        # fact separately. Use that same boundary instead of claiming omission.
        from context_builder.text_utils import build_tool_history_fact
        for legacy in projected:
            if legacy.get('event_type') not in {'tool_event','wander_activity'}:
                fact=build_tool_history_fact(legacy.get('role'),legacy.get('tool_summary'),
                                            legacy.get('tool_calls'),legacy.get('event_type',''))
                if fact:texts.append(fact)
        previews.append({'label':label,'text':redact('\n'.join(texts)),
                         'evidence':'current_rule_preview'})
    ids={str(row.get('message_id') or message_id)}
    ids.update(c['event_id'] for c in calls if c.get('event_id'))
    return {'actual':observed_event_views(ids),'previews':previews,
            'current_delivery':'ui_only' if all(c.get('delivery')=='ui_only' for c in calls) else 'not_observed',
            'note':('实际输入来自保留的请求快照；凭据、地址、图像载荷已隐藏。预览不证明该记录被某轮选中。'
                    '这里预览本事件；时间线中相邻活动可能使用承接表述，关闭盒则可能使用已生成摘要。'
                    '旧事件未冻结进记忆来源的回顾仍可在主聊天看到，但不会补进旧盒子；新收尾会同时保存这份内在记录。'
                    + ('旧版回执没有独立编号，预览范围为该消息附属的全部工具回执。' if not event_id and len(calls)>1 else ''))}


def material_view(message_id, event_id='', *, reader=None, archive_reader=None):
    """The very same read path AI uses, not a relabeled execution payload."""
    resolved = _receipt_row(message_id, event_id, reader=reader)
    if resolved is None:
        return None
    row, _ = resolved
    if row.get('event_type') != 'wander_activity':
        return {'status': 'not_supported', 'details': [],
                'note': '这类事件尚未接入按事件查阅的书柜入口。聊天上下文和原始回执仍可查看。'}
    if archive_reader is None:
        from behavior_scheduler.bookshelf_wander import read_event
        archive_reader = read_event
    result = archive_reader(str(row.get('message_id') or message_id))
    if result.get('status') != 'ok':
        return {'status': result.get('status') or 'unavailable', 'details': [],
                'note': redact(result.get('message') or '这条活动的来源记录暂时无法读取。')}
    return {'status': 'ok', 'details': [redact(text) for text in result['details']],
            'note': '这里与 AI 按事件查阅书柜时可读的材料一致。有些来源只提供线索，并非完整原文；这部分不会仅因展开卡片就加入聊天。'}
