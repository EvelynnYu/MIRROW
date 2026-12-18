"""Optional counting groups; they never change a box or its retrieval shape."""
from collections import Counter
from hashlib import sha256
import json

from .encoding import EncodingContractError
from .formal_box_sanitize import extract_object


def catalog(value, reserved_ids, *, strict=False, notes=None):
    if value is None:
        if notes is not None:
            notes.append('root.occasions:null_to_list')
        return {}
    if not isinstance(value, list):
        if strict:
            raise EncodingContractError(
                'formal_groups_occasions',
                repair_details=(f'root.occasions 必须是数组，实际类型：{type(value).__name__}',),
            )
        return {}
    result = {}
    for idx, item in enumerate(value):
        try:
            cleaned = extract_object(
                item,
                error_code='formal_groups_occasion',
                path=f'occasions[{idx}]',
                required=('occasion_id', 'topic'),
                notes=notes,
            )
        except EncodingContractError:
            if strict:
                raise
            continue
        identity, topic = cleaned['occasion_id'], cleaned['topic']
        if isinstance(identity, str):
            identity = identity.strip()
        if (not isinstance(identity, str) or not identity
                or identity in {*reserved_ids, *result, 'context'}
                or not isinstance(topic, str) or not topic.strip()):
            if strict:
                raise EncodingContractError(
                    'formal_groups_occasion',
                    repair_details=(f'occasions[{idx}] 的 occasion_id 或 topic 无效、为空或与现有编号冲突',),
                )
            continue
        result[identity] = topic.strip()
    return result


def reference_errors(boxes, occasions, *, strict, details=None):
    errors, referenced = [], set()
    for key, box in boxes.items():
        if strict and 'occasion_id' not in box:
            errors.append(f'formal_groups_occasion_missing:{key}')
            if details is not None:
                details.append(f'affairs[{key}] 缺少 occasion_id 字段（独立盒填空字符串 ""）')
        identity = box.get('occasion_id', '')
        if not isinstance(identity, str):
            if strict:
                errors.append(f'formal_groups_occasion_ref:{key}')
                if details is not None:
                    details.append(f'affairs[{key}].occasion_id 必须是字符串')
            else:
                box['occasion_id'] = ''
            continue
        if strict and identity and identity not in occasions:
            errors.append(f'formal_groups_occasion_ref:{key}')
            if details is not None:
                details.append(f'affairs[{key}].occasion_id ({identity}) 未在 occasions 目录中定义')
        elif identity:
            referenced.add(identity)
    if strict:
        for identity in occasions:
            if identity not in referenced:
                errors.append(f'formal_groups_occasion_unreferenced:{identity}')
                if details is not None:
                    details.append(f'occasions 中的同次编号 ({identity}) 未挂到任何盒上')
    return errors


def normalize(boxes, occasions):
    # Count surviving boxes, after empty/technical/duplicate boxes are removed.
    counts = Counter(box.get('occasion_id') for box in boxes)
    for box in boxes:
        identity = box.pop('occasion_id', '')
        if identity and counts[identity] >= 2:
            box.update(occasion_id=identity, occasion_topic=occasions.get(identity, identity))


def summary_projection(groups):
    """Counting metadata stays backend-only, including in summary batches."""
    return {**{k: v for k, v in groups.items() if k not in {'unallocated_part_refs', 'cross_box_corrections'}},
            'boxes': [{k: v for k, v in box.items() if k not in {'occasion_id', 'occasion_topic', 'cross_box_corrections'}}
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
