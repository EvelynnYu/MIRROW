"""Optional counting groups; they never change a box or its retrieval shape."""
from collections import Counter
from hashlib import sha256
import json

from .encoding import EncodingContractError


def catalog(value, reserved_ids):
    if not isinstance(value, list):
        raise EncodingContractError('formal_groups_occasions')
    result = {}
    for item in value:
        if not isinstance(item, dict) or set(item) != {'occasion_id', 'topic'}:
            raise EncodingContractError('formal_groups_occasion')
        identity, topic = item['occasion_id'], item['topic']
        if isinstance(identity, str):
            identity = identity.strip()
        if (not isinstance(identity, str) or not identity.strip()
                or identity in {*reserved_ids, *result, 'context'}
                or not isinstance(topic, str) or not topic.strip()):
            raise EncodingContractError('formal_groups_occasion')
        result[identity] = topic.strip()
    return result


def reference_errors(boxes, occasions, *, strict):
    errors, referenced = [], set()
    for key, box in boxes.items():
        if strict and 'occasion_id' not in box:
            errors.append(f'formal_groups_occasion_missing:{key}')
        identity = box.get('occasion_id', '')
        if not isinstance(identity, str) or (identity and identity not in occasions):
            errors.append(f'formal_groups_occasion_ref:{key}')
        elif identity:
            referenced.add(identity)
    if strict:
        errors.extend(f'formal_groups_occasion_unreferenced:{identity}'
                      for identity in occasions if identity not in referenced)
    return errors


def normalize(boxes, occasions):
    # Count surviving boxes, after empty/technical/duplicate boxes are removed.
    counts = Counter(box.get('occasion_id') for box in boxes)
    for box in boxes:
        identity = box.pop('occasion_id', '')
        if identity and counts[identity] >= 2:
            box.update(occasion_id=identity, occasion_topic=occasions[identity])


def summary_projection(groups):
    """Counting metadata stays backend-only, including in summary batches."""
    return {**{k: v for k, v in groups.items() if k != 'unallocated_part_refs'},
            'boxes': [{k: v for k, v in box.items() if k not in {'occasion_id', 'occasion_topic'}}
                      for box in groups['boxes']]}


def attributes(plan, rows, group):
    if not group.get('occasion_id'):
        return {}
    # Each production grouping call owns one day/session within a namespace.
    # Include that scope so independently generated local IDs cannot collide.
    scope = [getattr(plan.batch, 'source_namespace', 'mainline'), plan.batch.active_date,
             sorted({row.session_id for row in rows})]
    return {'formal_occasion_id': group['occasion_id'],
            'formal_occasion_topic': group['occasion_topic'],
            'formal_occasion_scope': sha256(json.dumps(scope, ensure_ascii=False).encode()).hexdigest()}
