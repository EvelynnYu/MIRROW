"""Operator-only stage recovery; old attempts and their cost reserves survive."""
import copy
import re
from memory_v2.day_settlement_checkpoint import _digest


def attempts(cycle):
    for component in cycle.get('components', {}).values():
        for stage in component.get('stages', {}).values():
            for old in stage.get('recovery_history', []):
                yield old, True
            if stage.get('output'):
                yield stage, False


def reviewed_return(output, *, fallback=None):
    """An explicit source correction is distinct from the provider's raw return."""
    correction = output.get('operator_correction')
    if not correction:
        return output['raw'] if fallback is None else fallback
    from .habit_cycle_io import Pending
    if (correction.get('original_raw_digest') != _digest(output['raw'])
            or correction.get('accepted_digest') != _digest(correction.get('accepted_raw'))
            or not correction.get('note')):
        raise Pending('cycle_operator_correction_changed')
    return correction['accepted_raw']


def accept_return(stage, *, expected_output_digest, accepted_raw, note):
    """Caller checks frozen sources/targets; the normal independent review still runs."""
    from .habit_cycle_io import Pending
    output = stage['output']
    if output.get('operator_correction'):
        if reviewed_return(output) != accepted_raw:
            raise Pending('cycle_operator_correction_already_selected')
        return False
    from .habit_cycle_io import compatible_json_return
    available = output.get('provider_status') == 'ok' or compatible_json_return(output) is not None
    if (_digest(output) != expected_output_digest or not available
            or output.get('raw_digest') != _digest(output.get('raw'))
            or not isinstance(accepted_raw, str) or not isinstance(note, str) or not note.strip()):
        raise Pending('cycle_operator_correction_invalid')
    output['operator_correction'] = {'original_raw_digest': _digest(output['raw']),
        'accepted_raw': accepted_raw, 'accepted_digest': _digest(accepted_raw), 'note': note}
    return True


def prepare_stage(cycle, request_id, name, *, expected_digest, generation):
    from .habit_cycle_io import Pending
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}', generation or ''):
        raise Pending('cycle_recovery_generation_invalid')
    record = cycle['components'][request_id]
    stage = record['stages'][name]
    if stage.get('recovery_generation') == generation:
        if stage.get('recovery_original_digest') != expected_digest:
            raise Pending('cycle_recovery_original_changed')
        return False
    if _digest(stage) != expected_digest:
        raise Pending('cycle_recovery_original_changed')
    output = stage.get('output', {})
    if (not output or output.get('provider_status') == 'ok'
            or output.get('request_dispatched') is False or record.get('status') == 'approved'):
        raise Pending('cycle_recovery_requires_failed_attempt')
    if not stage.get('cost_reserve_cny') and output.get('cost_estimate_cny') is None:
        raise Pending('cycle_recovery_unknown_reserve_missing')
    history = copy.deepcopy(stage.get('recovery_history', []))
    history.append({k: copy.deepcopy(v) for k, v in stage.items() if k != 'recovery_history'})
    replacement = {k: copy.deepcopy(stage[k]) for k in ('binding', 'measurement', 'wire')}
    replacement.update(recovery_history=history, recovery_generation=generation,
                       recovery_original_digest=expected_digest)
    record['stages'][name] = replacement
    record['status'] = 'pending'
    record['pending_reason'] = 'explicit_stage_recovery_prepared'
    return True
