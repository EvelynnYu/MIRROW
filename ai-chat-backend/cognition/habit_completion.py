"""Resolve pending processing from completed reviews of the same material."""
import json

from . import maintenance


def target_identity(targets):
    return [{k: t[k] for k in ('domain', 'entry_id', 'section')} for t in targets]


def covered(scope, receipt):
    """Close processing only; never approve the old report's claims."""
    proof = scope.get('evidence_proof')
    return bool(proof and receipt.get('status') == 'completed'
        and receipt.get('review_approved') is True
        and receipt.get('outcome') in {'supported_no_change', 'insufficient', 'conflicting', 'updated'}
        and not receipt.get('execution_errors')
        and receipt.get('source_date', '') >= scope['source_date']
        and scope.get('subject_id')
        and all(receipt.get(k) == scope.get(k) for k in ('subject_id', 'session_id', 'dimension'))
        and target_identity(receipt.get('baseline_targets', [])) == target_identity(scope.get('baseline_targets', []))
        and all(receipt.get('evidence_proof', {}).get(mid) == value for mid, value in proof.items()))


def pending_scopes(requests):
    from .habit_review import receipt_path
    result = []
    for request in requests:
        row = json.loads(receipt_path(request['id']).read_text('utf8'))
        if row['status'] != 'completed':
            result.append({key: row[key] for key in ('id', 'subject_id', 'source_date',
                'session_id', 'dimension', 'baseline_targets', 'evidence_proof')})
    return result


def resolve(root, receipts=None):
    """A cheap receipt comparison, with no source reread or model execution."""
    scopes = root.get('habit_pending_scopes', [])
    counts = root.get('habit_review', {})
    if not scopes or counts.get('pending') != len(scopes):
        return root
    if receipts is None:
        receipts = [json.loads(p.read_text('utf8')) for p in
                    (maintenance.folder() / 'habit_reviews').glob('*.json')]
    resolutions = []
    for scope in scopes:
        later = next((r for r in sorted(receipts, key=lambda r: r.get('source_date', ''), reverse=True)
                      if covered(scope, r)), None)
        if later:
            resolutions.append({'id': scope['id'], 'completed_by': later['id'],
                                'run_id': later['run_id'], 'source_date': later['source_date']})
    if not resolutions:
        return root
    revised = {'completed': counts['completed'] + len(resolutions),
               'pending': counts['pending'] - len(resolutions)}
    return {**root, 'habit_review': revised, 'habit_complete': revised['pending'] == 0,
            'habit_processing_resolutions': resolutions}
