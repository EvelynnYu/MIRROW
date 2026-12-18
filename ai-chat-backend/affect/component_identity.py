"""Exact feeling identity is independent of its mutable family and strength."""


def identity(item, normalize_label):
    return (item.get('owner'), normalize_label(item.get('label')),
            item.get('target_type') or 'unknown', item.get('target_id') or '')


def latest_by_identity(items, *, normalize_label, parse_time):
    latest = {}
    for item in items:
        key = identity(item, normalize_label)
        if not key[1]:
            key = (*key, item.get('component_id'))
        previous = latest.get(key)
        def rank(value):
            return (parse_time(value.get('last_reinforced_at') or value.get('started_at') or '').timestamp(),
                    parse_time(value.get('updated_at') or value.get('last_reinforced_at') or '').timestamp(),
                    str(value.get('component_id') or ''))
        if previous is None or rank(item) > rank(previous):
            latest[key] = item
    return list(latest.values())


def matching_component(items, incoming, *, normalize_label, parse_time):
    label = normalize_label(incoming.get('label'))
    if not label:
        return None
    target = incoming.get('target') or {}
    target_id = incoming.get('target_id') or target.get('id') or ''
    target_type = incoming.get('target_type') or target.get('type') or 'unknown'
    matches = [item for item in items if normalize_label(item.get('label')) == label
        and (not target_id or not item.get('target_id') or item['target_id'] == target_id)
        and (target_type == 'unknown' or item.get('target_type', 'unknown') == 'unknown'
             or item.get('target_type') == target_type)]
    if len({(item.get('target_type'), item.get('target_id')) for item in matches if item.get('target_id')}) > 1:
        return None
    return max(matches, key=lambda item: (
        bool(target_id and item.get('target_id') == target_id),
        parse_time(item.get('last_reinforced_at') or item.get('started_at') or '').timestamp(),
        str(item.get('component_id') or '')), default=None)
