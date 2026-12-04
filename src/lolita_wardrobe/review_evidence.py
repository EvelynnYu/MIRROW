"""Validate model observations and enforce structured evidence contradictions.

These checks guarantee response consistency, not that a model saw the pixels
correctly. No natural-language keyword matching or fashion preference inference.
"""
CONTRACT_VERSION = 'garment-check-v1'
FEATURES = ('color', 'sleeves', 'neckline', 'bodice', 'pattern')
STATUSES = {'matches', 'minor_change', 'changed', 'occluded', 'uncertain', 'not_applicable'}
LABELS = dict(color='主色', sleeves='袖长与连续袖管', neckline='领口', bodice='肩带与主要上身结构', pattern='主要柄图')


def validate_checks(value, *, preview_present, selected_ids=None, rendered_ids=None):
    if not isinstance(value, list) or not 1 <= len(value) <= 8:
        raise ValueError('逐件图片核对记录不完整')
    ids = []
    for item in value:
        if (not isinstance(item, dict) or set(item) != {'item_id', 'scope_status', 'source_facts', 'checks', 'differences'}
                or not isinstance(item['item_id'], str) or not 0 < len(item['item_id']) <= 64
                or not isinstance(item['scope_status'], str) or item['scope_status'] not in {'clear', 'uncertain'}
                or not isinstance(item['source_facts'], str) or not 0 < len(item['source_facts'].strip()) <= 600
                or not isinstance(item['checks'], dict) or set(item['checks']) != set(FEATURES)
                or any(not isinstance(status, str) or status not in STATUSES for status in item['checks'].values())
                or not isinstance(item['differences'], list) or len(item['differences']) > 5
                or any(not isinstance(text, str) or not 0 < len(text.strip()) <= 200 for text in item['differences'])):
            raise ValueError('逐件图片核对格式无效')
        ids.append(item['item_id'])
        applies = preview_present and (rendered_ids is None or item['item_id'] in rendered_ids)
        if not applies and any(status != 'not_applicable' for status in item['checks'].values()):
            raise ValueError('未提供该单品预览，不能声明生成一致性')
        if applies and item['checks']['color'] == 'not_applicable':
            raise ValueError('已生成单品缺少主色核对')
        if 'changed' in item['checks'].values() and not item['differences']:
            raise ValueError('关键结构变化缺少对应观察')
    if len(ids) != len(set(ids)) or selected_ids is not None and set(ids) != set(selected_ids):
        raise ValueError('逐件核对与本次选品不一致')


def has_uncertain_scope(checks):
    return any(item['scope_status'] == 'uncertain' for item in checks)


def preview_status(checks, current):
    statuses = [status for item in checks for status in item['checks'].values()]
    if 'changed' in statuses:
        return 'major_drift'
    if 'uncertain' in statuses and current != 'major_drift':
        return 'uncertain'
    return current


def held_observations(checks, items):
    selected = {item['id']: item for item in items}
    result = []
    for item in checks:
        selected_item = selected.get(item['item_id'], {})
        name = selected_item.get('name') or ('未命名' + selected_item.get('category', '单品'))
        if item['scope_status'] == 'uncertain':
            result.append(f'“{name}”在参考图中的选中部件范围尚未确认。')
        changed = [LABELS[key] for key, status in item['checks'].items() if status == 'changed']
        uncertain = [LABELS[key] for key, status in item['checks'].items() if status == 'uncertain']
        if changed:
            result.append(f'“{name}”的预览核对报告了{"、".join(changed)}变化，需对照原图确认。')
        if uncertain:
            result.append(f'“{name}”的预览中{"、".join(uncertain)}尚无法核对。')
    return result
