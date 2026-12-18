"""Keep a direct reply with the turn it closes before summary batching."""
from .formal_box_parts import parts


def join_final_reply(rows, groups):
    boxes = groups['boxes']
    if len(boxes) < 2:
        return groups
    previous, tail = boxes[-2:]
    refs = tail['source_refs']
    if len(refs) not in (1, 3):
        return groups
    boundary = previous['source_refs'][-1]
    turn_refs = [boundary, *refs]
    indices = [int(ref[1:]) - 1 for ref in turn_refs]
    if indices != list(range(indices[0], indices[0] + len(indices))):
        return groups
    if any(not row.technical_status for row in rows[indices[-1] + 1:]):
        return groups
    turn = [rows[i] for i in indices]
    if [r.role for r in turn] != ['user', 'assistant'] * (len(turn) // 2):
        return groups
    if any(r.source_kind != 'chat' or r.event_type or r.technical_status for r in turn):
        return groups
    if (previous.get('occasion_id') != tail.get('occasion_id')
            or any(b.get('activity_id') or b.get('cross_box_corrections') for b in (previous, tail))):
        return groups
    # Shared or partially assigned turns can carry separate topics in one message.
    turn_set = set(turn_refs)
    if any(turn_set.intersection(b['source_refs']) for b in boxes[:-2]):
        return groups
    for ref, row in zip(turn_refs, turn):
        owner = previous if ref == boundary else tail
        if any(p['ref'] not in owner['owned_part_refs'] for p in parts(ref, row.content)):
            return groups
    merged = {**previous, 'source_refs': previous['source_refs'] + refs,
              'owned_part_refs': previous['owned_part_refs'] + tail['owned_part_refs']}
    corrections = previous.get('corrections', []) + tail.get('corrections', [])
    if corrections:
        merged['corrections'] = corrections
    occasion = merged.get('occasion_id')
    if occasion and not any(b.get('occasion_id') == occasion for b in boxes[:-2]):
        merged.pop('occasion_id')
        merged.pop('occasion_topic', None)
    return {**groups, 'boxes': [*boxes[:-2], merged]}
