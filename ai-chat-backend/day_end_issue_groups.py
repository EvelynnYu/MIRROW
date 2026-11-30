"""Group repeated historical reminders without changing their resolution state."""


def group_book_failures(items):
    """Self and interest share one generation in the four-book pipeline."""
    groups = {}
    for item in items:
        if item.get('shared_book_root') and item['lane'] in {'self', 'interest'} and not item.get('resolved'):
            groups.setdefault((item['date'], item['shared_book_root']), []).append(item)
    replacements, hidden = {}, set()
    for group in groups.values():
        if len(group) != 2 or {r['lane'] for r in group} != {'self', 'interest'}:
            continue
        head = next(r for r in group if r['lane'] == 'self')
        replacements[head['id']] = {**head, 'label': '自我书（含兴趣）',
            'related_issues': [{k: r[k] for k in ('id', 'date', 'lane')} for r in group]}
        hidden.update(r['id'] for r in group if r['lane'] == 'interest')
    return [replacements.get(r['id'], r) for r in items if r['id'] not in hidden]


def group_habit_reminders(items):
    pending = [item for item in items if item['lane'] == 'habit' and not item.get('resolved')]
    if len(pending) < 2:
        return items
    pending.sort(key=lambda item: (item['date'], item['id']), reverse=True)
    head = {**pending[0], 'related_issues': [
        {key: item[key] for key in ('id', 'date', 'root_id', 'detail_reason') if key in item}
        for item in pending], 'historical_reminder_count': len(pending)}
    head['label'] = '习惯复核待办'
    head['detail_reason'] = (f"合并了 {len(pending)} 个日期的待审记录；不是今天新增的错误数量。"
                             + pending[0].get('detail_reason', ''))
    ids = {item['id'] for item in pending}
    return [head, *[item for item in items if item['id'] not in ids]]
