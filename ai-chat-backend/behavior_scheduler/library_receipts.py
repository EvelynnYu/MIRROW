"""Reading receipts preserve original prose and actionable catalog references."""
from .receipt_text import block, fields, state


def passage_reference(receipt, body, **identity):
    """Offsets in the delivered receipt let a reader cite the actual work, excluding catalog prose."""
    if not body:
        return {}
    start = receipt.find(body)
    if start == -1:
        return {}
    return {'shelf_passage': {**identity, 'offset': start, 'length': len(body)}}


def body(value):
    if 'overview' in value:
        return '身体说明（现行）\n' + str(value['overview'])
    return '身体说明（现行）\n' + block(
        {k: value[k] for k in ('systems', 'records', 'event_names') if k in value},
        {'event_names': '自主活动名称'}, omit=('source',))



def essays(value, offset=0):
    from wander_manager.essays import related_works
    if value is None:
        return '未找到这篇随笔。'
    parts = ['AI 写的随笔（其中的故事和幻想属于创作）']
    keys = ('id', 'title', 'keyword', 'created_at')
    if 'items' in value:
        parts.append(f"共 {value['total']} 篇，本页 {len(value['items'])} 篇。")
    else:
        keys += ('content',)
    for item in value.get('items', [value]):
        parts.append(fields(item, keys, labels={'id': '随笔编号', 'keyword': 'K 动笔时想到的词'}))
        parts.extend(f"{kind}《{ref['title']}》 · {ref['created_at'][:10]} · 编号 {ref['id']}"
                     for kind, ref in related_works(item))
    if 'items' in value:
        end = offset + len(value['items'])
        if end < value['total']:
            parts.append(f'下一页起点：{end}')
    else:
        picture = value.get('illustration') or {}
        if picture.get('status') == 'ready':
            parts.append(f'K 当时为这篇随笔选的配图画面：{picture["scene"]}')
    return '\n'.join(parts)


def xhs_archive(value):
    if 'text' in value:
        return value['text']
    parts = ['小红书本地历史索引（非新通知，本次未操作手机）']
    parts.extend(fields(row, ('event_id', 'date', 'text')) for row in value.get('items') or [])
    if not value.get('items'):
        parts.append('未找到匹配记录。')
    # Preserve the actual lookup boundary, never assert a complete archive.
    if value.get('scope'):
        parts.append('查询范围：' + str(value['scope']))
    return '\n'.join(parts)


def cognition(value):
    parts = ['现行认知书主题；未分类不等于没有相关认识。', f"匹配 {value['total']} 个主题。"]
    if value.get('unclassified_count'):
        parts.append(f"另有 {value['unclassified_count']} 项尚未分类。")
    entry = value.get('entry')
    for row in value.get('topics') or []:
        parts.append(fields(row, ('name', 'domain', 'entry_id', 'topic_id', 'revision', 'subject_id',
                                  'knower_id', 'section', 'kind', 'basis', 'scope', 'state', 'types', 'areas', 'context')))
        # The detail result carries both the selected subsection and its whole
        # page. Keep the whole page once, including conditions and exceptions.
        if row.get('body') and (not entry or row['body'] not in str(entry.get('body') or '')):
            parts.append('所选主题原文：' + row['body'])
    if entry:
        parts.append('现行书页完整原文：\n' + str(entry.get('body') or ''))
    if value.get('next_offset') is not None:
        parts.append(f"下一页起点：{value['next_offset']}")
    return '\n'.join(parts)
