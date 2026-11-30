"""Read cross-day consumption progress from existing receipts, never book prose."""
import json
from . import maintenance

MODE = 'book-integrated-habits-v1'


def key(domain, subject, dimension):
    # Editorial revisions and theme regrouping do not reset material progress.
    return (domain, subject, dimension)


def history(source_date, session_id):
    result = {}
    def add(identity, record):
        result.setdefault(identity, []).append(record)
    for path in (maintenance.folder() / 'habit_reviews').glob('*.json'):
        row = json.loads(path.read_text('utf-8'))
        if row.get('session_id') != session_id or row.get('source_date', '') >= source_date:
            continue
        for domain in {t['domain'] for t in row.get('baseline_targets', [])}:
            add(key(domain, row['subject_id'], row['dimension']), {
                'source_date': row['source_date'], 'status': row['status'],
                'checkpoint_day': row['checkpoint_day'], 'first_material_date': row['first_material_date'],
                'observed_sources': row.get('observed_evidence_proof', row.get('evidence_proof', {})),
                'origin': 'legacy', 'id': row['id']})
    for path in (maintenance.folder() / 'daily_runs').glob('*.json'):
        row = json.loads(path.read_text('utf-8'))
        if row.get('session_id') != session_id or row.get('source_date', '') >= source_date:
            continue
        context = row.get('habit_context', {})
        if context.get('version') != MODE:
            continue
        for packet in context['packets']:
            add(key(packet['domain'], packet['subject_id'], packet['dimension']), {
                **{k: packet[k] for k in ('checkpoint_day', 'first_material_date', 'observed_sources')},
                'observation_records': {r['id']: r for r in packet['evidence'] if r['id'] in packet['observed_sources']},
                'source_date': row['source_date'], 'status': packet['status'],
                'origin': MODE, 'id': row['id']})
    for rows in result.values():
        rows.sort(key=lambda r: (r['source_date'], r['checkpoint_day'], r['id']))
    return result


def completed(rows):
    accepted = [r for r in rows if r['status'] == 'completed']
    proof = {}
    for row in accepted:
        if row['origin'] == MODE:
            proof = dict(row['observed_sources'])
        else:
            proof.update(row['observed_sources'])
    return max((r['checkpoint_day'] for r in accepted), default=0), proof


def unfinished(rows):
    # A failed book's saved response belongs to its original day. New days
    # continue ordinary digestion without paying for that same backlog again.
    return any(r['origin'] == MODE and r['status'] != 'completed' for r in rows)
