"""Pack intact summary material; keep day-wide source addresses on the wire."""
from copy import deepcopy
from dataclasses import dataclass
import json
from types import SimpleNamespace

from .encoding import EncodingContractError
from .day_settlement_checkpoint import CheckpointError, _digest, atomic_write
from .formal_box_parts import canonical_part
from .formal_box_sanitize import decode_json_object
from .formal_box_summary import messages


TARGET_BYTES = 60000


@dataclass(frozen=True)
class SummaryBatch:
    groups: dict
    messages: list
    payload_bytes: int


def whole_batch(rows, groups, *, include_nodes: bool = True):
    request = messages(rows, groups, include_nodes=include_nodes)
    return SummaryBatch(groups, request, len(request[1]['content'].encode('utf8')))


def _pack(base, system, materials, first, groups):
    by_id = {box['box_id']: box for box in groups['boxes']}
    subset = {**groups, 'boxes': [by_id[box['box_id']] for box in materials],
              'non_event_source_refs': groups['non_event_source_refs'] if first else []}
    # Keep backend diagnostics with the batch, while preserving the existing
    # model projection and its checkpoint identity byte for byte.
    visible = {box['box_id']: box for box in base['fixed_groups']['boxes']}
    supplied = {**base['fixed_groups'], 'boxes': [visible[box['box_id']] for box in subset['boxes']],
                'non_event_source_refs': subset['non_event_source_refs']}
    payload = {**base, 'fixed_groups': supplied, 'box_materials': materials,
               'non_event_material': base['non_event_material'] if first else []}
    content = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
    return SummaryBatch(subset, [system, {'role': 'user', 'content': content}], len(content.encode('utf8')))


def plan_batches(rows, groups, *, target_bytes=TARGET_BYTES, include_nodes: bool = True):
    """The byte target packs boxes, never truncates or splits a single box."""
    if target_bytes <= 0:
        raise ValueError('formal_summary_batch_target')
    request = messages(rows, groups, include_nodes=include_nodes)
    base = json.loads(request[1]['content'])
    batches, pending = [], []
    for box in base['box_materials']:
        candidate = _pack(base, request[0], [*pending, box], not batches, groups)
        if pending and candidate.payload_bytes > target_bytes:
            batches.append(_pack(base, request[0], pending, not batches, groups))
            pending = []
        pending.append(box)
    if pending:
        batches.append(_pack(base, request[0], pending, not batches, groups))
    return tuple(batches)


def resume_batches(rows, groups, *, checkpoint, target_bytes=TARGET_BYTES, include_nodes: bool = True):
    """Freeze request boundaries before dispatch; tuning cannot resend old work."""
    path = checkpoint.path.with_suffix('.batches.json')
    whole = whole_batch(rows, groups, include_nodes=include_nodes)
    try:
        saved = json.loads(path.read_text('utf8'))
    except FileNotFoundError:
        # Old whole returns and unknown calls keep their original request.
        batches = (whole,) if checkpoint.path.exists() else plan_batches(rows, groups, target_bytes=target_bytes, include_nodes=include_nodes)
        plan = {'box_batches': [[box['box_id'] for box in batch.groups['boxes']] for batch in batches],
                'request_digests': [_digest(batch.messages) for batch in batches]}
        atomic_write(path, {'identity': checkpoint.identity, 'plan': plan, 'plan_digest': _digest(plan)})
        return batches
    except (ValueError, TypeError) as exc:
        raise CheckpointError('formal_summary_batch_plan_invalid') from exc
    if not isinstance(saved, dict) or saved.get('identity') != checkpoint.identity:
        raise CheckpointError('formal_summary_batch_plan_identity')
    plan = saved.get('plan')
    if not isinstance(plan, dict) or saved.get('plan_digest') != _digest(plan):
        raise CheckpointError('formal_summary_batch_plan_changed')
    partitions = plan.get('box_batches')
    if (not isinstance(partitions, list) or not partitions
            or any(not isinstance(part, list) or not part for part in partitions)
            or [bid for part in partitions for bid in part] != [b['box_id'] for b in groups['boxes']]):
        raise CheckpointError('formal_summary_batch_plan_boxes')
    base = json.loads(whole.messages[1]['content'])
    materials = {box['box_id']: box for box in base['box_materials']}
    batches = [_pack(base, whole.messages[0], [materials[bid] for bid in ids], index == 0, groups)
               for index, ids in enumerate(partitions)]
    if plan.get('request_digests') != [_digest(batch.messages) for batch in batches]:
        raise CheckpointError('formal_summary_batch_plan_request_changed')
    return tuple(batches)


def validate_return(raw, storage, rows, groups, *, parser):
    """Validate each batch with the existing complete-source parser.

    Only local parser aliases change. Original messages, offsets, returned JSON
    and day-wide addresses remain intact for final assembly and checkpoints.
    """
    notes = []
    value = decode_json_object(raw, root_error='formal_summary_root', required=('boxes',), notes=notes)
    if not isinstance(value['boxes'], list):
        raise EncodingContractError(
            'formal_summary_root',
            repair_details=(f'root.boxes 必须是数组，实际类型：{type(value["boxes"]).__name__}',),
        )
    wanted = {ref for box in groups['boxes'] for ref in box['source_refs']}
    wanted.update(groups['non_event_source_refs'])
    selected = [(f's{i}', row) for i, row in enumerate(rows, 1) if f's{i}' in wanted]
    aliases = {ref: f's{i}' for i, (ref, _) in enumerate(selected, 1)}

    def local_part(ref):
        if not isinstance(ref, str):
            raise EncodingContractError('formal_summary_batch_evidence_ref')
        parent, separator, part = ref.rpartition(':p')
        if not separator or parent not in aliases:
            raise EncodingContractError('formal_summary_batch_evidence_ref')
        return aliases[parent] + separator + part

    def translate_evidence_ref(ref):
        if not isinstance(ref, str):
            return ref
        parent, separator, part = ref.rpartition(':p')
        if not separator or parent not in aliases:
            return f'__out_of_batch__:{ref}'
        return aliases[parent] + separator + part

    local_groups = {'boxes': [{**box, 'source_refs': [aliases[ref] for ref in box['source_refs']],
                     'owned_part_refs': [local_part(ref) for ref in box['owned_part_refs']]}
                    for box in groups['boxes']],
                    'non_event_source_refs': [aliases[ref] for ref in groups['non_event_source_refs']]}
    translated = deepcopy(value)
    for idx, box in enumerate(translated['boxes']):
        if not isinstance(box, dict):
            raise EncodingContractError(
                'formal_summary_fields',
                repair_details=(f'boxes[{idx}] 必须是 JSON 对象，实际类型：{type(box).__name__}',),
            )
        raw_evidence = box.get('behavior_evidence')
        if isinstance(raw_evidence, list):
            for evidence in raw_evidence:
                if isinstance(evidence, dict) and 'evidence_ref' in evidence:
                    evidence['evidence_ref'] = translate_evidence_ref(evidence.get('evidence_ref'))
        raw_nodes = box.get('nodes')
        if isinstance(raw_nodes, list):
            for node in raw_nodes:
                if not isinstance(node, dict):
                    continue
                for key in ('refs', 'context_refs'):
                    refs = node.get(key)
                    if isinstance(refs, list):
                        node[key] = [
                            translate_evidence_ref(canonical_part(ref.strip()) if isinstance(ref, str) else ref)
                            for ref in refs
                        ]
    local_rows = tuple(row for _, row in selected)
    local_plan = SimpleNamespace(batch=storage.batch,
        batch_sources=tuple(row.as_batch_source_ref() for row in local_rows))
    parser(translated, local_plan, local_rows, local_groups)
    return value
