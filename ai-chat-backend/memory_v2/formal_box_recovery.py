"""Explicitly accepted group recovery with the original return kept verbatim."""
import hashlib
import json
from .day_settlement_checkpoint import CheckpointError, _digest, atomic_write


def output(state):
    accepted = state.get('operator_recovery')
    if not accepted:
        return state['raw_output']
    original, recovered = state['identity'], accepted['checkpoint']
    if (accepted.get('original_raw_digest') != _digest(state['raw_output'])
            or recovered.get('raw_digest') != _digest(recovered.get('raw_output'))
            or recovered.get('status') != 'returned'
            or recovered['raw_output'].get('status') != 'ok'
            or any(recovered['identity'].get(k) != original.get(k)
                   for k in ('sources', 'schema_digest', 'max_tokens', 'model_id'))
            or recovered['identity'].get('request_digest') != _digest(accepted['request'])
            or accepted.get('accepted_digest') != _digest(accepted.get('accepted_raw'))):
        raise CheckpointError('formal_box_recovery_changed')
    return {**recovered['raw_output'], 'raw_content': accepted['accepted_raw']}


def accept_groups(checkpoint, *, expected_original_sha256, recovered, request,
                  accepted_raw, operator_note):
    return _accept(checkpoint, expected_original_sha256=expected_original_sha256,
        recovered=recovered, request=request, accepted_raw=accepted_raw,
        operator_note=operator_note, suffix=':groups')


def accept_summary(checkpoint, *, expected_original_sha256, recovered, request,
                   accepted_raw, operator_note):
    return _accept(checkpoint, expected_original_sha256=expected_original_sha256,
        recovered=recovered, request=request, accepted_raw=accepted_raw,
        operator_note=operator_note, suffix=':summaries')


def _accept(checkpoint, *, expected_original_sha256, recovered, request,
            accepted_raw, operator_note, suffix):
    """Caller verifies sources/semantics and backs up before this local adoption."""
    prior = checkpoint.path.read_bytes()
    state = json.loads(prior)
    if (state.get('identity') != checkpoint.identity
            or not checkpoint.identity['kind'].endswith(suffix)):
        raise CheckpointError('formal_box_checkpoint_identity')
    if state.get('operator_recovery'):
        if state['operator_recovery']['accepted_digest'] != _digest(accepted_raw):
            raise CheckpointError('formal_box_recovery_already_selected')
        output(state)
        return False
    if hashlib.sha256(prior).hexdigest() != expected_original_sha256:
        raise CheckpointError('formal_box_recovery_original_changed')
    if not isinstance(operator_note, str) or not operator_note.strip():
        raise CheckpointError('formal_box_recovery_review_missing')
    state['operator_recovery'] = {
        'original_sha256': expected_original_sha256, 'original_raw_digest': _digest(state['raw_output']),
        'checkpoint': recovered, 'request': request, 'accepted_raw': accepted_raw,
        'accepted_digest': _digest(accepted_raw), 'operator_note': operator_note,
        'operator_edited': accepted_raw != recovered['raw_output']['raw_content']}
    output(state)
    atomic_write(checkpoint.path, state)
    return True
