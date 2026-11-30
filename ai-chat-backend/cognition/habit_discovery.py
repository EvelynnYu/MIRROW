"""Carry sparse habit evidence and reviewed conflicts into existing book writers."""
import json

from . import maintenance, habit_review

VERSION = 'habit-discovery-handoff-v1'


def feedback(source_date, session_id, domain):
    """Only current, independently reviewed source-backed counterexamples."""
    from .habit_batches import check_sources
    result, runs = [], {}
    for path in (maintenance.folder() / 'habit_reviews').glob('*.json'):
        receipt = json.loads(path.read_text('utf8'))
        if receipt.get('source_date') != source_date or receipt.get('session_id') != session_id:
            continue
        findings = [f for f in receipt.get('revision_feedback', []) if f['target']['domain'] == domain]
        if not findings or not receipt.get('review_approved'):
            continue
        rid = receipt['run_id']
        if rid not in runs:
            runs[rid] = json.loads((maintenance.folder() / 'runs' / (rid + '.json')).read_text('utf8'))
        frozen = runs[rid]['extraction_material']
        request = next(r for r in frozen['review_requests'] if r['id'] == receipt['id'])
        evidence = [r for r in frozen['space'] if r['id'] in request['reference_ids']]
        if habit_review.proof(evidence) != receipt['evidence_proof']:
            raise ValueError('habit_revision_sources_changed')
        check_sources([request], evidence)
        by_id = {r['id']: r for r in evidence}
        for finding in findings:
            if not set(finding['source_ids']) <= by_id.keys():
                raise ValueError('habit_revision_source_missing')
            result.append({'subject_id': receipt['subject_id'], 'entity_name': '',
                'source_date': source_date, 'reference_ids': finding['source_ids'],
                'text': '旧认识复核发现需要重新比较的材料：' + finding['statement'] + '\n复核意见：' + finding['reason']
                    + '\n请结合原话与现行书页判断是否需要修订；该意见本身不是事实来源。',
                'target': finding['target'], 'evidence': evidence})
    return result


def prepare(evidence, source_date, session_id):
    from .habit_evidence import leads
    from .device_habit_evidence import leads as device_leads
    from .other_observations import related
    # Calendar age and a minimum number of recording days do not select which
    # sparse clues are worth understanding. The existing semantic writer does.
    current = [*leads(source_date, session_id, review_days=1, window_days=0),
               *device_leads(source_date, review_days=1, window_days=0)]
    previous, prior_sources, seen_sources = {}, {}, set()
    candidates = []
    for path in (maintenance.folder() / 'other_runs').glob('*.json'):
        state = json.loads(path.read_text('utf8'))
        if (state.get('session_id') == session_id and state.get('source_date', '') < source_date
                and state.get('status') in {'completed', 'completed_with_rejections'}):
            seen_sources.update(r['id'] for r in state.get('analysis', {}).get('evidence', []))
            if state.get('habit_discovery', {}).get('version') == VERSION:
                candidates.append(state)
    if candidates:
        prior = max(candidates, key=lambda r: r['source_date'])['habit_discovery']
        previous, prior_sources = prior.get('lead_proofs', {}), prior.get('lead_sources', {})
    proofs, source_proofs, changed = {}, {}, []
    for lead in current:
        key = lead['subject_id'] + ':' + (lead.get('lead_dimension') or lead['device_field'])
        proof = maintenance.digest({'evidence': lead['evidence'], 'frequency': lead.get('frequency_evidence', [])})
        proofs[key] = proof
        source_proofs[key] = habit_review.proof(lead['evidence'])
        if previous.get(key) != proof:
            # All original statements for this changed dimension stay available,
            # including sparse older examples, plans, corrections and counterexamples.
            anchors = [r['id'] for r in lead['evidence'] if r.get('source_kind', 'private_chat') == 'private_chat'
                       and (prior_sources.get(key, {}).get(r['id']) != source_proofs[key][r['id']]
                            if key in prior_sources else r['id'] not in seen_sources)]
            if anchors:
                from .habit_baseline_sources import collect
                from .maintenance_sources import merge_evidence
                context, coverage = collect([], {}, session_id, source_date, context_anchor_ids=anchors)
                if coverage.get('context', {}).get('lookup_status') == 'unavailable':
                    raise ValueError('habit_discovery_context_unavailable')
                known = {r['id']: r for r in lead['evidence']}
                if any(r['id'] in known and any(r.get(k) != known[r['id']].get(k)
                       for k in ('text', 'speaker', 'timestamp', 'active_date')) for r in context):
                    raise ValueError('habit_discovery_source_changed')
                lead = {**lead, 'evidence': merge_evidence(lead['evidence'],
                    [known.get(r['id'], r) for r in context])}
            changed.append(lead)
    return {'version': VERSION, 'lead_proofs': proofs, 'lead_sources': source_proofs,
            'observations': [*related(evidence, session_id, source_date, limit=None),
                             *changed, *feedback(source_date, session_id, 'other')]}


async def revise_world(result, llm, *, source_date, session_id):
    """A conflict uses the existing proposal/review/commit path, once per source."""
    from .maintenance_sources import merge_evidence
    import asyncio
    observations = await asyncio.to_thread(feedback, source_date, session_id, 'world')
    if not observations:
        return result
    evidence = merge_evidence(*(o['evidence'] for o in observations))
    revised = await maintenance.run_evidence(evidence, llm, source_date=source_date, session_id=session_id,
        factual=True, generation=VERSION + ':' + maintenance.digest(observations), review_findings=observations)
    return {**result, 'items': list(dict.fromkeys([*result.get('items', []), *revised.get('items', [])])),
            'status': 'completed_with_rejections' if 'completed_with_rejections' in
                      {result['status'], revised['status']} else result['status']}
