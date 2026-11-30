"""Due cross-day material joins the responsible book's one ordinary digestion."""
from . import books, habit_book_progress as progress
from .maintenance_sources import merge_evidence
from .habit_review import checkpoint


def collect_leads(source_date, session_id):
    from .habit_evidence import leads as chat
    from .device_habit_evidence import leads as device
    return [*chat(source_date, session_id, review_days=1, window_days=0),
            *device(source_date, review_days=1, window_days=0)]


def prepare(source_date, session_id, *, leads=None, history=None, snapshot=None, context_reader=None):
    from .habit_baseline import targets
    from .habit_context_sources import collect
    from .habit_frequency_evidence import select
    from memory_v2.conversation_source import ConversationSource
    history = progress.history(source_date, session_id) if history is None else history
    snapshot = {d: books.catalog(d) for d in ('self', 'other', 'world')} if snapshot is None else snapshot
    leads = collect_leads(source_date, session_id) if leads is None else leads
    if context_reader is None:
        def context_reader(ids):
            source = ConversationSource(books.ROOT / 'events/event_chronicle.db', canonical_sessions_only=True)
            return collect(source, ids, session_id, source_date)
    packets, waiting, retained = [], 0, 0
    for lead in leads:
        subject = lead['subject_id']
        dimension = lead.get('lead_dimension') or lead.get('device_field')
        if not dimension:
            raise books.BookError('跨日行为材料缺少领域')
        rows = [{**row, 'identity_basis': row.get('identity_basis') or
                 ('producer_device_observation' if row.get('source_kind') == 'sentinel_day_fact'
                  else 'validated_canonical_chat')}
                for row in lead.get('evidence', []) if row.get('active_date') and row['active_date'] < source_date]
        schedule = [r for r in rows if 'schedule_evidence_ids' not in lead or r['id'] in lead['schedule_evidence_ids']]
        if not schedule:
            continue
        bound = targets(snapshot, subject, dimension)
        domains = {t['domain'] for t in bound} | {
            domain for domain, person, area in history if (person, area) == (subject, dimension)}
        if not domains:
            domains = {'self' if subject == 'k' else 'other'}
        observed = {r['id']: books.revision(r['text']) for r in rows}
        for domain in sorted(domains):
            previous = history.get(progress.key(domain, subject, dimension), [])
            first = min([r['active_date'] for r in schedule] + [r['first_material_date'] for r in previous])
            due = checkpoint(first, source_date)
            last_checkpoint, consumed = progress.completed(previous)
            if not due or due['checkpoint_day'] <= last_checkpoint:
                waiting += 1
                continue
            if progress.unfinished(previous):
                retained += 1
                continue
            changed = [r for r in rows if observed[r['id']] != consumed.get(r['id'])]
            # Legacy proofs also contain adjacent context; those are not deleted
            # observations. Only compare removals within the new observation ledger.
            old_integrated = [r for r in previous if r['origin'] == progress.MODE and r['status'] == 'completed']
            removed = sorted(set(old_integrated[-1]['observed_sources']) - set(observed)) if old_integrated else []
            prior_records = {mid: row for record in old_integrated
                             for mid, row in record.get('observation_records', {}).items()}
            if not changed and not removed:
                waiting += 1
                continue
            anchors = [r['id'] for r in changed if r.get('source_kind', 'private_chat') == 'private_chat']
            context, coverage = context_reader(anchors) if anchors else ([], {})
            known = {r['id']: r for r in changed}
            if any(r['id'] in known and any(r.get(k) != known[r['id']].get(k)
                   for k in ('text', 'speaker', 'timestamp', 'active_date')) for r in context):
                raise books.BookError('跨日行为来源在读取期间变化')
            evidence = merge_evidence(changed, [r for r in context if r['id'] not in known])
            packets.append({'domain': domain, 'subject_id': subject, 'dimension': dimension,
                'first_material_date': first, **due, 'previous_checkpoint_day': last_checkpoint,
                'targets': [{k: t[k] for k in ('entry_id', 'section')} for t in bound if t['domain'] == domain],
                'observed_sources': observed, 'changed_source_ids': [r['id'] for r in changed],
                'removed_source_ids': removed, 'evidence': evidence, 'context_coverage': coverage,
                'withdrawn_observations': [{**prior_records.get(mid, {'id': mid}),
                    'source_status': '原观察已从当前有效材料中撤回，保留旧记录供辨认变化'} for mid in removed],
                'frequency_evidence': select(lead.get('frequency_evidence', []), evidence),
                'status': 'pending'})
    return {'version': progress.MODE, 'packets': packets, 'waiting_groups': waiting,
            'retained_failed_groups': retained}


def attach(material, packets):
    """Use the book's single source namespace; no per-request citation numbering."""
    from .habit_frequency_evidence import model_rows
    n_of = {row['id']: n for n, row in enumerate(material['source_map'], 1)}
    material['payload']['cross_day_observations'] = [{
        **{k: p[k] for k in ('subject_id', 'dimension', 'first_material_date', 'due_date',
                             'checkpoint_day', 'previous_checkpoint_day')},
        'sources': [n_of[r['id']] for r in p['evidence']],
        'new_or_changed_sources': [n_of[mid] for mid in p['changed_source_ids']],
        'withdrawn_observation_count': len(p['removed_source_ids']),
        'withdrawn_observations': p.get('withdrawn_observations', []),
        'frequency_evidence': model_rows(p['frequency_evidence'], n_of),
        'material_scope': '本次节点新增或修订的观察及完整对话语境；既有认识在 entries，旧来源仍保存在历史中。',
    } for p in packets]


def counts(state):
    packets = state['habit_context']['packets']
    done = sum(p['status'] == 'completed' for p in packets)
    state['habit_review'] = {'completed': done, 'pending': len(packets) - done}
    state['habit_complete'] = done == len(packets)
