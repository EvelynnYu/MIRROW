"""Collect independent source-allocation errors for the existing correction turn."""
from .formal_box_contract import background_allowed
from .formal_box_parts import canonical_part, parts
from .formal_box_sanitize import dedup_preserve_order


def _record(target, message):
    if target is not None:
        target.append(message)


def collect(assignments, rows, boxes, *, strict_coverage=False, details=None, notes=None):
    expected = {f's{i}' for i in range(1, len(rows) + 1)}
    covered, ignored, unallocated, errors = set(), [], [], []
    for a_idx, assignment in enumerate(assignments):
        if not isinstance(assignment, dict) or not {'source_ref', 'allocations'} <= set(assignment):
            errors.append('formal_groups_assignment')
            if not isinstance(assignment, dict):
                _record(details, f'assignments[{a_idx}] 必须是 JSON 对象，实际类型：{type(assignment).__name__}')
            else:
                missing_keys = [k for k in ('source_ref', 'allocations') if k not in assignment]
                _record(details, f'assignments[{a_idx}] 缺少必需字段：{", ".join(missing_keys)}')
            continue
        extra_assignment = [str(k) for k in assignment if k not in {'source_ref', 'allocations'}]
        if extra_assignment:
            _record(notes, f'assignments[{a_idx}]:ignored_keys={",".join(extra_assignment)}')
        ref = assignment['source_ref']
        if not isinstance(ref, str) or ref not in expected or ref in covered:
            errors.append('formal_groups_sources')
            if not isinstance(ref, str):
                _record(details, f'assignments[{a_idx}].source_ref 必须是字符串')
            elif ref not in expected:
                _record(details, f'assignments[{a_idx}].source_ref ({ref}) 不在有效范围 s1..s{len(rows)} 内')
            else:
                _record(details, f'assignments[{a_idx}].source_ref ({ref}) 重复出现')
            continue
        covered.add(ref)
        available = [p['ref'] for p in parts(ref, rows[int(ref[1:]) - 1].content)]
        allocations = assignment['allocations']
        if allocations is None:
            _record(notes, f'assignments[{ref}].allocations:null_to_list')
            allocations = []
        if not isinstance(allocations, list):
            errors.append('formal_groups_part_assignments')
            _record(details, f'assignments[{ref}].allocations 必须是数组，实际类型：{type(allocations).__name__}')
            continue
        allocations = [{**a, 'part_refs': [canonical_part(p, source=ref) for p in a['part_refs']]}
                       if isinstance(a, dict) and isinstance(a.get('part_refs'), list) else a
                       for a in allocations]
        # Preserve the existing widening rule: out-of-range slices can use the
        # whole message only when other valid slices already cover it.
        named = {p for a in allocations if isinstance(a, dict)
                 and isinstance(a.get('part_refs'), list)
                 and all(isinstance(p, str) and p in available for p in a['part_refs'])
                 for p in a['part_refs']}
        selected, seen = {}, set()
        for index, allocation in enumerate(allocations, 1):
            code = f'formal_groups_part_refs:{ref}:allocation{index}'
            if not isinstance(allocation, dict) or not {'affair_id', 'part_refs'} <= set(allocation):
                errors.append(f'formal_groups_part_assignments:{ref}:allocation{index}')
                if not isinstance(allocation, dict):
                    _record(details, f'assignments[{ref}].allocations[{index - 1}] 必须是 JSON 对象')
                else:
                    missing_keys = [k for k in ('affair_id', 'part_refs') if k not in allocation]
                    _record(details, f'assignments[{ref}].allocations[{index - 1}] 缺少必需字段：{", ".join(missing_keys)}')
                continue
            extra_alloc = [str(k) for k in allocation if k not in {'affair_id', 'part_refs'}]
            if extra_alloc:
                _record(notes, f'assignments[{ref}].allocations[{index - 1}]:ignored_keys={",".join(extra_alloc)}')
            key, chosen = allocation['affair_id'], allocation['part_refs']
            if not isinstance(key, str) or key not in {*boxes, 'context'} or key in seen:
                errors.append(code)
                if not isinstance(key, str):
                    _record(details, f'assignments[{ref}].allocations[{index - 1}].affair_id 必须是字符串')
                elif key in seen:
                    _record(details, f'assignments[{ref}].allocations[{index - 1}].affair_id ({key}) 在同一消息内重复')
                else:
                    _record(details, f'assignments[{ref}].allocations[{index - 1}].affair_id ({key}) 未在 affairs 中定义')
                continue
            seen.add(key)
            if not isinstance(chosen, list) or not chosen or not all(isinstance(p, str) for p in chosen):
                errors.append(code)
                _record(details, f'assignments[{ref}].allocations[{index - 1}].part_refs 必须是非空字符串数组（可选：{", ".join(available)} 或 ["*"]）')
                continue
            deduped = dedup_preserve_order(chosen)
            if len(deduped) != len(chosen):
                _record(notes, f'assignments[{ref}].allocations[{index - 1}].part_refs:dedup')
            chosen = deduped
            if chosen == ['*']:
                chosen = available
            elif invalid := [p for p in chosen if p not in available]:
                if any(not p.startswith(ref + ':p') for p in invalid):
                    errors.append(code)
                    _record(details, f'assignments[{ref}].allocations[{index - 1}].part_refs 含不属于本消息的片段 {invalid[0]}（可选：{", ".join(available)} 或 ["*"]）')
                    continue
                if not set(available) <= named:
                    errors.append(f'formal_groups_part_refs_unknown:{ref}:{invalid[0]}')
                    _record(details, f'assignments[{ref}].allocations[{index - 1}].part_refs 含不存在片段 {invalid[0]}（本消息仅可选：{", ".join(available)}）')
                    continue
                chosen = available
            selected[key] = [p for p in available if p in chosen]
        if selected:
            unallocated.extend(p for p in available
                               if p not in {p for refs in selected.values() for p in refs})
        selected.pop('context', None)
        if not selected:
            ignored.append(ref)
        for key, owned in selected.items():
            boxes[key]['source_refs'].append(ref)
            boxes[key]['owned_part_refs'].extend(owned)
    if missing := expected - covered:
        if strict_coverage or (not assignments and any(not background_allowed(r) for r in rows)):
            missing_refs = sorted(missing, key=lambda ref: int(ref[1:]))
            errors.append('formal_groups_coverage:' + ','.join(missing_refs))
            sample = ', '.join(missing_refs[:10]) + ('...' if len(missing_refs) > 10 else '')
            _record(details, f'assignments 遗漏来源：{sample}（不需要成盒的写 "allocations": []）')
        else:
            ignored.extend(sorted(missing, key=lambda ref: int(ref[1:])))
    # The caller raises the combined errors before returning any groups.
    return ignored, unallocated, errors
