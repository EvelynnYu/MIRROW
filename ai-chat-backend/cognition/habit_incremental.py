"""New material is a new scoped review; yesterday's attempts remain immutable.

The existing 7/28/90 checkpoint and exact book revision define the family.
Unchanged failed material is recovered explicitly, never re-extracted merely
because another daily world run was created.
"""
import json

from . import books, maintenance

START_DATE = '2026-11-05'
FIELDS = ('review_family_id', 'observed_evidence_proof', 'observed_frequency_proof',
          'observed_coverage_digest', 'previous_review_id', 'review_scope', 'incremental_source_ids')
GUIDE = ('本请求的 review_scope=incremental_changes_with_context 时，new_sources 是本轮新增材料，'
         '其余原话是对应完整情境及既有认识的来源。只报告本轮材料实际支持的具体认识或材料不足；'
         '已有结论和此前未决报告各自保留，本轮结果只覆盖本请求，不代表重新认证整个历史领域。')


def receipts(folder, source_date, session_id):
    result = {}
    modified = {}
    for path in folder.glob('*.json'):
        row = json.loads(path.read_text('utf8'))
        if row.get('session_id') != session_id or row.get('source_date', '') > source_date:
            continue
        family = row.get('review_family_id', row['id'])
        result.setdefault(family, []).append(row)
        modified[row['id']] = path.stat().st_mtime_ns
    for rows in result.values():
        rows.sort(key=lambda r: (r.get('source_date', ''), modified[r['id']]))
    return result


def scope(request, rows, previous, snapshot, *, source=None, retain_unsettled=False):
    """Return a complete new component, or None when no new work exists."""
    from .habit_review import proof
    from .habit_baseline import material_stats
    from .habit_baseline_sources import collect
    from .habit_frequency_evidence import select
    from .maintenance_sources import merge_evidence

    family = request['id']
    current = proof(rows)
    coverage_digest = maintenance.digest(request.get('source_coverage'))
    history = previous.get(family, [])
    latest = history[-1] if history else None
    old = (latest.get('observed_evidence_proof', latest.get('evidence_proof', {}))
           if latest else {})
    old_frequency = (latest.get('observed_frequency_proof', latest.get('frequency_proof'))
                     if latest else None)
    old_coverage = (latest.get('observed_coverage_digest', maintenance.digest(latest.get('source_coverage')))
                    if latest else None)
    if latest and current == old and request.get('frequency_proof') == old_frequency and coverage_digest == old_coverage:
        return None  # Pending and unknown attempts keep their original recovery owner.

    result = {**request, 'review_family_id': family,
              'observed_evidence_proof': current,
              'observed_frequency_proof': request.get('frequency_proof'),
              'observed_coverage_digest': coverage_digest,
              'review_scope': 'checkpoint_full_material'}
    selected = rows
    if latest:
        result['previous_review_id'] = latest['id']
        added = set(current) - set(old)
        unchanged_old = bool(old) and all(current.get(mid) == digest for mid, digest in old.items())
        if added and unchanged_old:
            # Preserve original messages and whole linked/time-window context.
            # No arbitrary tail, quote truncation or word-based topic filtering.
            supported = next((r for r in reversed(history) if r.get('status') == 'completed'
                or (r.get('claim_support') and r.get('review_approved')
                    and r.get('review_decision', {}).get('contract') == 'habit-once-v1')), {})
            support_ids = {e['message_id'] for c in supported.get('claim_support', [])
                           for e in c.get('evidence', []) if e.get('message_id') in current}
            if retain_unsettled:
                if 'review_context_source_ids' in latest:
                    support_ids.update(mid for mid in latest['review_context_source_ids'] if mid in current)
                elif (latest.get('status') != 'completed' or latest.get('outcome') in {'insufficient', 'conflicting'}
                      or any(r.get('result') in {'insufficient', 'contradicted'} for r in latest.get('candidate_results', []))):
                    # Old receipts did not map negative candidates back to source IDs.
                    support_ids.update(mid for mid in latest.get('evidence_proof', {}) if mid in current)
            anchors = [r['id'] for r in rows if r['id'] in added | support_ids
                       and r.get('source_kind', 'private_chat') == 'private_chat']
            linked, coverage = collect(request.get('baseline_targets', []), snapshot,
                request['source_session_id'], request['review_source_date'], source=source,
                context_anchor_ids=anchors)
            # Linked/current sources must agree with the already validated lead.
            known = {r['id']: r for r in rows}
            if any(r['id'] in known and any(r.get(k) != known[r['id']].get(k)
                   for k in ('text', 'speaker', 'timestamp', 'active_date')) for r in linked):
                raise ValueError('habit_incremental_context_changed')
            selected = merge_evidence([r for r in rows if r['id'] in added | support_ids],
                                      [known.get(r['id'], r) for r in linked])
            frequency = select(request.get('frequency_evidence', []), selected)
            result.update(review_scope='incremental_changes_with_context',
                incremental_source_ids=[r['id'] for r in rows if r['id'] in added],
                reference_ids=[r['id'] for r in selected], source_coverage=coverage,
                material_stats=material_stats(selected, as_of=request['review_source_date']),
                frequency_evidence=frequency, frequency_proof=maintenance.digest(frequency))
        # Changed/deleted old evidence and changed frequency bindings require a
        # fresh full review. Preserve the previous successful/failed receipt.
        result['id'] = maintenance.digest({'family': family, 'material': current,
            'frequency': result['observed_frequency_proof'], 'coverage': coverage_digest,
            'previous': latest['id'], 'scope': result['review_scope']})
    return result, selected
