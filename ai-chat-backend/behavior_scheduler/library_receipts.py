from .receipt_text import fields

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
