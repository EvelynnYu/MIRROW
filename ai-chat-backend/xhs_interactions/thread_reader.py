"""Bounded full-thread reading for native Xiaohongshu comment/@ notifications."""
import re

from xhs_publish.publisher import display_text, labels

_EXPAND_PATTERN = re.compile(r'展开\s*(?:\d+\s*条|更多|全部)?\s*回复')
_END_LABELS = frozenset({'- 到底了 -', '没有更多评论', '没有更多了'})
_COLLAPSE_LABELS = frozenset({'收起', '收起回复'})


def is_indented_comment(root, row_dict) -> bool:
    """Return True when the native row is visually indented inside a thread."""
    from .native import box

    parents = {c: p for p in root.iter() for c in p}
    container = parents.get(row_dict['row'])
    container_left = (
        box(container)[0]
        if container is not None and container.get('class') == 'androidx.recyclerview.widget.RecyclerView'
        else 0
    )
    return box(row_dict['row'])[0] > container_left + 16


def _ordered_screen_rows(root):
    from .native import box, comment_rows

    rows = []
    for row in comment_rows(root):
        bounds = tuple(box(row['row']))
        rows.append({
            'actor_name': row['actor_name'],
            'text': row['text'],
            'is_reply': is_indented_comment(root, row),
            'bounds': bounds,
            'raw': row,
        })
    rows.sort(key=lambda item: (item['bounds'][1], item['bounds'][0]))
    return rows


def _entry_key(entry):
    return (entry['actor_name'], display_text(entry['text']), entry['role'])


def _merge_ordered(existing, incoming, *, after_expand=False):
    """Merge adjacent or expanded comment slices without dropping seen items."""
    if not existing:
        return list(incoming)
    if not incoming:
        return list(existing)
    existing_keys = [_entry_key(item) for item in existing]
    incoming_keys = [_entry_key(item) for item in incoming]

    for k in range(min(len(existing), len(incoming)), 0, -1):
        if existing_keys[-k:] == incoming_keys[:k]:
            return [*existing, *incoming[k:]]

    span = len(incoming_keys)
    for start in range(len(existing_keys) - span + 1):
        if existing_keys[start:start + span] == incoming_keys:
            return list(existing)

    if after_expand:
        first_key = incoming_keys[0]
        for idx in range(len(existing_keys) - 1, -1, -1):
            if existing_keys[idx] == first_key:
                incoming_set = set(incoming_keys)
                extra_tail = [item for item in existing[idx:] if _entry_key(item) not in incoming_set]
                return [*existing[:idx], *incoming, *extra_tail]

    return [*existing, *incoming]


def _floor_expand_targets(root, *, min_y, max_y, seen_expands):
    """Find unseen clickable reply-expansion controls within the active floor."""
    from .native import box

    parents = {c: p for p in root.iter() for c in p}
    targets = []
    seen_here = set()
    for node in root.iter('node'):
        label = (node.get('text') or node.get('content-desc') or '').strip()
        if not _EXPAND_PATTERN.fullmatch(label):
            continue
        target = node
        while target in parents and target.get('clickable') != 'true':
            target = parents[target]
        if target.get('clickable') != 'true':
            continue
        coords = tuple(box(target))
        if coords[2] <= coords[0] or coords[3] <= coords[1]:
            continue
        if coords[1] < min_y or (max_y is not None and coords[3] > max_y):
            continue
        key = (label, coords)
        if key in seen_expands or key in seen_here:
            continue
        seen_here.add(key)
        targets.append((key, target, coords[1]))
    targets.sort(key=lambda item: item[2])
    return [(key, target) for key, target, _ in targets]


def _has_floor_collapse(root, *, min_y, max_y):
    from .native import box

    for node in root.iter('node'):
        label = (node.get('text') or node.get('content-desc') or '').strip()
        if label not in _COLLAPSE_LABELS:
            continue
        coords = box(node)
        if coords[2] <= coords[0] or coords[3] <= coords[1]:
            continue
        if coords[1] >= min_y and (max_y is None or coords[3] <= max_y):
            return True
    return False


async def collect_comment_thread(
    native,
    matched_actor,
    matched_text,
    *,
    matched_is_reply,
    max_up=4,
    max_down=10,
    max_comments=80,
):
    """Collect the parent comment and sub-replies of the active thread."""
    from .native import as_row
    from .post_navigation import _screen_dims, note_material as parse_note_material

    matched_norm = display_text(matched_text)

    def build_entry(row):
        entry = {
            'actor_name': row['actor_name'],
            'text': row['text'],
            'role': 'reply' if row['is_reply'] else 'root',
        }
        if row['actor_name'] == matched_actor and display_text(row['text']) == matched_norm:
            entry['is_target'] = True
        return entry

    def floor_slice_from(rows, start_idx):
        result = []
        floor_end_y = None
        hit_next_root = False
        for i in range(start_idx, len(rows)):
            row = rows[i]
            if i == start_idx:
                result.append(build_entry(row))
                continue
            if not row['is_reply']:
                floor_end_y = row['bounds'][1]
                hit_next_root = True
                break
            result.append(build_entry(row))
        return result, floor_end_y, hit_next_root

    w, h = _screen_dims(native.rows)

    # Phase A: find the root of this comment floor.
    rows = _ordered_screen_rows(native.root)
    target_idx = next(
        (
            i for i, r in enumerate(rows)
            if r['actor_name'] == matched_actor and display_text(r['text']) == matched_norm
        ),
        None,
    )
    root_key = None
    reached_top = False
    up_buf = []

    if not matched_is_reply:
        root_key = (matched_actor, matched_norm)
        reached_top = True
    else:
        search_end = target_idx if target_idx is not None else len(rows) - 1
        root_idx = None
        for i in range(search_end, -1, -1):
            if not rows[i]['is_reply']:
                root_idx = i
                break
        if root_idx is not None:
            root_key = (rows[root_idx]['actor_name'], display_text(rows[root_idx]['text']))
            reached_top = True
            up_buf, _, _ = floor_slice_from(rows, root_idx)
        else:
            below_limit = len(rows)
            for i in range(search_end + 1, len(rows)):
                if not rows[i]['is_reply']:
                    below_limit = i
                    break
            up_buf = [build_entry(r) for r in rows[:below_limit]]
            seen_up = set()
            for _ in range(max_up):
                sig = tuple((r['actor_name'], r['text'], r['bounds']) for r in rows)
                if sig in seen_up or parse_note_material(native.root, native.rows):
                    break
                seen_up.add(sig)
                await native.device.swipe(round(w * 0.5), round(h * 0.35), round(w * 0.5), round(h * 0.75))
                await native.observe()
                rows = _ordered_screen_rows(native.root)
                overlap_idx = None
                if up_buf:
                    head_key = _entry_key(up_buf[0])
                    overlap_idx = next(
                        (i for i, r in enumerate(rows) if _entry_key(build_entry(r)) == head_key),
                        None,
                    )
                end_idx = overlap_idx if overlap_idx is not None else len(rows) - 1
                if not rows or end_idx < 0:
                    continue
                found_root = None
                for i in range(end_idx, -1, -1):
                    if not rows[i]['is_reply']:
                        found_root = i
                        break
                if found_root is not None:
                    root_row = rows[found_root]
                    root_key = (root_row['actor_name'], display_text(root_row['text']))
                    reached_top = True
                    prefix = [build_entry(r) for r in rows[found_root:end_idx + 1]]
                    up_buf = _merge_ordered(prefix, up_buf)
                    break
                prefix = [build_entry(r) for r in rows[:end_idx + 1]]
                up_buf = _merge_ordered(prefix, up_buf)

    # Phase B: walk downward through the floor, expanding hidden sub-replies until end or cap.
    collected = list(up_buf)
    seen_expands = set()
    seen_swipes = set()
    passed_root = root_key is None or matched_is_reply is False
    reached_bottom = False
    hit_limit = False
    after_expand = False

    for step in range(max_down + 1):
        rows = _ordered_screen_rows(native.root)
        root_idx = None
        if root_key is not None:
            root_idx = next(
                (
                    i for i, r in enumerate(rows)
                    if not r['is_reply']
                    and r['actor_name'] == root_key[0]
                    and display_text(r['text']) == root_key[1]
                ),
                None,
            )
        if root_idx is not None:
            passed_root = True
            start_idx = root_idx
            min_y = rows[root_idx]['bounds'][1]
            part, floor_end_y, hit_next_root = floor_slice_from(rows, start_idx)
        elif passed_root:
            part = []
            floor_end_y = None
            hit_next_root = False
            for row in rows:
                if not row['is_reply']:
                    floor_end_y = row['bounds'][1]
                    hit_next_root = True
                    break
                part.append(build_entry(row))
            min_y = 0
        else:
            part = []
            floor_end_y = None
            hit_next_root = False
            for row in rows:
                if not row['is_reply']:
                    floor_end_y = row['bounds'][1]
                    hit_next_root = True
                    break
                part.append(build_entry(row))
            min_y = 0

        if part:
            collected = _merge_ordered(collected, part, after_expand=after_expand)
        after_expand = False
        if hit_next_root:
            reached_bottom = True

        if len(collected) >= max_comments:
            collected = collected[:max_comments]
            hit_limit = True
            break

        expand_targets = _floor_expand_targets(
            native.root,
            min_y=min_y,
            max_y=floor_end_y,
            seen_expands=seen_expands,
        )
        if expand_targets and step < max_down:
            key, target = expand_targets[0]
            seen_expands.add(key)
            after_expand = True
            await native.tap(as_row(target))
            continue

        if reached_bottom:
            break
        if _has_floor_collapse(native.root, min_y=min_y, max_y=floor_end_y):
            reached_bottom = True
            break
        if any(label in labels(native.rows) for label in _END_LABELS):
            reached_bottom = True
            break

        screen_sig = (
            tuple((r['actor_name'], r['text'], r['bounds']) for r in rows),
            tuple(sorted(set(labels(native.rows)))),
        )
        if screen_sig in seen_swipes:
            reached_bottom = True
            break
        if step == max_down:
            hit_limit = True
            break

        seen_swipes.add(screen_sig)
        await native.device.swipe(round(w * 0.5), round(h * 0.76), round(w * 0.5), round(h * 0.30))
        await native.observe()

    if not any(item.get('is_target') for item in collected):
        target_entry = {
            'actor_name': matched_actor,
            'text': matched_text,
            'role': 'reply' if matched_is_reply else 'root',
            'is_target': True,
        }
        collected.append(target_entry)

    scope = (
        'native_comment_thread_complete'
        if reached_top and reached_bottom and not hit_limit
        else 'native_comment_thread_bounded_partial'
    )
    return collected, scope
