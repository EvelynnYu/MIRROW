"""Explicit review retry identity; the original transport record stays intact."""
import hashlib
import json
import re


def recovery_record(folder, original_path, identity, pins, recovery):
    from .continuation_review_transport import ReviewTransportError
    from .day_settlement_checkpoint import _digest
    if (not isinstance(recovery, dict)
            or set(recovery) != {'generation', 'original_sha256', 'page_id'}
            or not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}', str(recovery.get('generation', '')))
            or not re.fullmatch(r'[0-9a-f]{64}', str(recovery.get('original_sha256', '')))
            or not re.fullmatch(r'continuation_page_[0-9a-f]+', str(recovery.get('page_id', '')))):
        raise ReviewTransportError('review_recovery_identity_invalid')
    original = original_path.read_bytes()
    if hashlib.sha256(original).hexdigest() != recovery['original_sha256']:
        raise ReviewTransportError('review_recovery_original_changed')
    prior = json.loads(original)
    if prior.get('identity') != identity or prior.get('sources') != pins:
        raise ReviewTransportError('review_sources_changed_requires_explicit_recovery')
    attempts = prior.get('attempts', [])
    if not attempts or any(a.get('status') == 'returned' for a in attempts):
        raise ReviewTransportError('review_recovery_requires_failed_attempt')
    # The reviewed page and exact paid wire are both pinned. A normal request
    # does not create a recovery generation; an operator must supply this claim.
    identity = {**identity, 'recovery': dict(recovery)}
    return folder / ('transport-recovery-' + _digest(identity) + '.json'), identity
