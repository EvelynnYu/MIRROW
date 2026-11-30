"""Collect independent source-allocation errors for the existing correction turn."""
from .formal_box_parts import parts


def collect(assignments, rows, boxes):
    expected = {f's{i}' for i in range(1, len(rows) + 1)}
    covered, ignored, unallocated, errors = set(), [], [], []
    for assignment in assignments:
        if not isinstance(assignment, dict) or set(assignment) != {'source_ref', 'allocations'}:
            errors.append('formal_groups_assignment')
            continue
        ref = assignment['source_ref']
        if not isinstance(ref, str) or ref not in expected or ref in covered:
            errors.append('formal_groups_sources')
            continue
        covered.add(ref)
        available = [p['ref'] for p in parts(ref, rows[int(ref[1:]) - 1].content)]
        allocations = assignment['allocations']
        if not isinstance(allocations, list):
            errors.append('formal_groups_part_assignments')
            continue
        # Preserve the existing widening rule: out-of-range slices can use the
        # whole message only when other valid slices already cover it.
        named = {p for a in allocations if isinstance(a, dict)
                 and isinstance(a.get('part_refs'), list)
                 and all(isinstance(p, str) and p in available for p in a['part_refs'])
                 for p in a['part_refs']}
        selected, seen = {}, set()
        for index, allocation in enumerate(allocations, 1):
            code = f'formal_groups_part_refs:{ref}:allocation{index}'
            if not isinstance(allocation, dict) or set(allocation) != {'affair_id', 'part_refs'}:
                errors.append(f'formal_groups_part_assignments:{ref}:allocation{index}')
                continue
            key, chosen = allocation['affair_id'], allocation['part_refs']
            if not isinstance(key, str) or key not in {*boxes, 'context'} or key in seen:
                errors.append(code)
                continue
            seen.add(key)
            if (not isinstance(chosen, list) or not chosen
                    or not all(isinstance(p, str) for p in chosen)
                    or len(chosen) != len(set(chosen))):
                errors.append(code)
                continue
            if chosen == ['*']:
                chosen = available
            elif invalid := [p for p in chosen if p not in available]:
                if any(not p.startswith(ref + ':p') for p in invalid):
                    errors.append(code)
                    continue
                if not set(available) <= named:
                    errors.append(f'formal_groups_part_refs_unknown:{ref}:{invalid[0]}')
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
        errors.append('formal_groups_coverage:'
                      + ','.join(sorted(missing, key=lambda ref: int(ref[1:]))))
    # The caller raises the combined errors before returning any groups.
    return ignored, unallocated, errors
